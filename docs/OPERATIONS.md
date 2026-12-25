# Operations Guide (operator only)

How to run QuoteRoom as a business: set up the platform, start trials, onboard paying customers,
ship updates and handle support. Customers never need this document.

> **Never put real secrets in this file, in the repo, or in chats.** Database URLs (they contain the
> password), `SECRET_KEY`s, `DATA_ENCRYPTION_KEY`s and API keys belong only in Vercel's environment
> variables and your password manager. Keep your customer list (name, subdomain, Vercel project, Neon URLs, admin
> username) in your password manager.
>
> **Placeholders in this guide are in CAPITALS**, e.g. `PASTE_DIRECT_URL_HERE`. Always replace them
> with the real value; never run a command that still contains a placeholder.

---

## 1. How it all fits together

| What | Where | Notes |
|---|---|---|
| Code | GitHub `QuotationsTemplate`, branch `main` | One repo for everything |
| Marketing site + public demo | Vercel project `quotations-template` → `www.quote-room.co.in` | `MARKETING_SITE=1`, `DEMO_MODE=1`, own Neon DB (wiped nightly) |
| Free trials | ONE Vercel project `trials` + ONE Neon database, one schema per trial → `NAME.quote-room.co.in` | `TENANT_MODE=1` |
| Each paying customer | Their own Vercel project + their own Neon database → `NAME.quote-room.co.in` | Same repo, own env vars |
| DNS | GoDaddy → `quote-room.co.in` | One CNAME per trial/customer |

```
 Your Mac (terminal)            Neon (cloud databases)              Vercel (websites)
 python -m flask …  ──direct──▶  trials DB / customer DB  ◀──pooled──  app at NAME.quote-room.co.in
```

- Commands you run on your Mac connect **over the internet to the Neon database** named in
  `DATABASE_URL`. Creating a trial, extending a plan or running migrations changes data **in Neon**.
- Vercel runs the same code from GitHub against the same database, so the website sees those changes
  on the next page load. **No Vercel deploy is needed for data changes.**
- Only `git push` changes the website's code. **Every Vercel project builds from `main`**, so a push
  redeploys the demo, the trials app and every customer.

### Two database URLs per Neon project

| URL | How to recognise it | Where it goes |
|---|---|---|
| **Pooled** | host contains `-pooler` | Vercel → `DATABASE_URL` |
| **Direct** | same host **without** `-pooler` | your Mac, for `python -m flask …` commands |

Where to find them: Neon → project → **Connect** → copy the string. **Connection pooling ON** = pooled,
**OFF** = direct. (Or take the pooled string and delete `-pooler` from the host.) The password is the
same in both.

---

## 2. One-time setup on your Mac

In Terminal:

```bash
cd ~/Documents/Harshith/QuotationTemplate
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

The last line must end with **"Successfully installed …"**.

**Every new Terminal window:** go to the folder and activate the venv before any command:

```bash
cd ~/Documents/Harshith/QuotationTemplate
source venv/bin/activate
```

You'll see `(venv)` at the start of the prompt. Always run commands as **`python -m flask …`**
(not just `flask …`): your Mac also has a Homebrew Flask, and `python -m flask` guarantees the
project's own one is used.

### Pointing a command at a database

```bash
export DATABASE_URL="PASTE_DIRECT_URL_HERE"
```

- **Keep the double quotes.** The URL contains `&`, which the terminal otherwise treats as
  "run in background", and the variable silently isn't set.
- Paste the **whole** string copied from Neon (Connect → pooling OFF).
- Check it before running anything (should print `0`):
  ```bash
  echo "$DATABASE_URL" | grep -c "PASTE_"
  ```
- See where it points, with the password hidden (safe to share):
  ```bash
  echo "$DATABASE_URL" | sed -E 's#://([^:]+):[^@]+@#://\1:****@#'
  ```
- When finished: `unset DATABASE_URL`

**Most commands also need that project's encryption key** (the same `DATA_ENCRYPTION_KEY` as in its
Vercel project), so they can read and write the encrypted data:

```bash
export DATA_ENCRYPTION_KEY="PASTE_THAT_PROJECTS_KEY_HERE"
```

Always set both together, for the **same** project, and clear both when finished:
`unset DATABASE_URL DATA_ENCRYPTION_KEY`. (Plan and company-lock commands work without the key.)

Optional, so trial commands print real addresses: `export TENANT_BASE_DOMAIN=quote-room.co.in`

### Generating a SECRET_KEY
A new one for **every** Vercel project; never reuse one:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### Generating a DATA_ENCRYPTION_KEY
Also a new one for **every** Vercel project (demo, trials, each customer). Run inside the venv:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Save it in your password manager **next to that customer's entry** before adding it to Vercel.
**If this key is lost, that customer's data can't be recovered by anyone.** Never change it in Vercel
without following "Rotating an encryption key" (section 3e).

---

## 3. Platform setup (already done; for reference or rebuilding)

### 3a. Domain `quote-room.co.in` → marketing site
1. Vercel → `quotations-template` → **Settings → Domains → Add** → enter only `quote-room.co.in`,
   keep **"Redirect apex domains to www"** ticked (don't also type the www version, as it's added for you).
2. Vercel shows the records. In **GoDaddy → quote-room.co.in → DNS**:
   - **Edit** the existing A record for `@` (often "Parked") → value `216.198.79.1` (or whatever Vercel
     shows). There must be only one A record for `@`; delete extras.
   - **Edit** the existing CNAME `www` → the value Vercel shows (e.g. `xxxx.vercel-dns-017.com`, without the final dot).
   - Make sure **Forwarding** is off for the domain.
3. Vercel → **Refresh** until both show **Valid Configuration**. HTTPS is automatic.

### 3b. Marketing + demo project env vars (`quotations-template`)

| Name | Value |
|---|---|
| `FLASK_ENV` | `production` |
| `SECRET_KEY` | new random value |
| `DATA_ENCRYPTION_KEY` | new key (section 2) |
| `DATABASE_URL` | demo DB **pooled** URL |
| `MARKETING_SITE` | `1` |
| `MARKETING_WHATSAPP` | your business WhatsApp number, digits only, e.g. `919876543210` |
| `MARKETING_PRODUCT_NAME` | `QuoteRoom` |
| `MARKETING_LEGAL_NAME`, `MARKETING_CONTACT_EMAIL`, `MARKETING_ADDRESS`, `MARKETING_JURISDICTION` | shown on /privacy and /terms |
| `DEMO_MODE` | `1` |
| `DEMO_PASSWORD` | random value (visitors use the one-click demo, not a password) |
| `CRON_SECRET` | random value (lets the nightly cron reset the demo) |
| `META_PIXEL_ID`, `GOOGLE_ADS_ID`, `GOOGLE_ADS_CONVERSION` | when you start ads (they only load after a visitor accepts the cookie notice) |
| `LEADS_PASSWORD` | a long random password (section 2 "SECRET_KEY" command works); opens `/leads` |

Region: **Settings → Functions → Function Region → Singapore (sin1)**.
Demo database first-time setup (direct URL **and** the demo key exported): `python -m flask db upgrade` then
`python -m flask seed-demo`.

**The demo database is wiped and reloaded every night (~02:00 IST).** Never use it for anything
else, and never set `DEMO_MODE` on a customer project. Manual reset: Vercel → `quotations-template`
→ **Settings → Cron Jobs → Run**.

### 3c. Trials project (`trials`)
1. **Neon:** new project `trials`, region **AWS Asia Pacific (Singapore)**. Save pooled + direct URLs.
2. **Vercel → Add New → Project** → import `QuotationsTemplate`, name it `trials`. Env vars:

   | Name | Value |
   |---|---|
   | `FLASK_ENV` | `production` |
   | `SECRET_KEY` | new random value |
   | `DATA_ENCRYPTION_KEY` | new key (section 2) |
   | `DATABASE_URL` | trials **pooled** URL |
   | `TENANT_MODE` | `1` |
   | `TENANT_BASE_DOMAIN` | `quote-room.co.in` |
   | `SUPPORT_WHATSAPP` | your number, digits only |

   Don't set `MARKETING_SITE`, `DEMO_MODE`, `CRON_SECRET`, `ADMIN_*` or `COMPANY_*` here.
3. Region **Singapore (sin1)**, then deploy.
4. Expected: the project's own `….vercel.app` address shows **"Not found"**; that's correct,
   because it isn't a trial address.
5. **Don't run `python -m flask db upgrade` on the trials database.** Trial tables are created per
   trial by `trial create`.

### 3d. Rotating a database password (do this if a URL ever leaks, e.g. pasted in a chat)
1. Neon → project → **Roles** → `neondb_owner` → **Reset password**.
2. Neon → **Connect** → copy the new **pooled** string → Vercel project → **Settings → Environment
   Variables** → edit `DATABASE_URL` → save → **Deployments → ⋯ → Redeploy**.
3. Save the new direct + pooled strings in your password manager; delete the old ones.

### 3e. Encryption keys

Every project has its own `DATA_ENCRYPTION_KEY` (in its Vercel env vars and your password manager).
It encrypts customer details, amounts, rates and payment secrets in that project's database.
**A database must only ever be used with its own project's key.** Using another project's key
makes that data unreadable until the right key is used.

#### Turning encryption on for projects created before October 2026 (one time)

Do these in order. The app refuses to start without its key, so the key must be in Vercel
**before** the new code is deployed.

**Step 1: install the new library (once, on your Mac).**
```bash
cd ~/Documents/Harshith/QuotationTemplate
source venv/bin/activate
git pull
python -m pip install -r requirements.txt
```

**Step 2: create one key per project.** Run this once for each project (demo, trials, each existing
customer). Each run prints a different key:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
Save each key in your password manager **next to that project's entry** (e.g. "QuoteRoom demo –
DATA_ENCRYPTION_KEY") before doing anything else.

**Step 3: add each key to its Vercel project.** Vercel → project → **Settings → Environment
Variables** → Key `DATA_ENCRYPTION_KEY`, Value = that project's key, Environment **Production** → Save.
Demo key → `quotations-template`. Trials key → `trials`. Each customer's key → their project.

**Step 4: deploy.** Push the code to `main` (or ask Claude to). Check the sites still open.
They keep working with the old, unencrypted values until step 5.

**Step 5: encrypt the existing data, one database at a time.** Each block sets that project's
direct URL and key, runs the command, then clears both. Paste the real values in place of the
CAPITALS (keep the double quotes).

Demo database:
```bash
export DATABASE_URL="PASTE_DEMO_DIRECT_URL_HERE"
export DATA_ENCRYPTION_KEY="PASTE_DEMO_KEY_HERE"
python -m flask db upgrade && python -m flask bootstrap
unset DATABASE_URL DATA_ENCRYPTION_KEY
```
Expected last lines: `Admin user already exists — skipped.`, `Reference data already present — skipped.`,
`Encryption: encrypted rows in projects (…), payments (…), …`

Trials database (all trials at once):
```bash
export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
export DATA_ENCRYPTION_KEY="PASTE_TRIALS_KEY_HERE"
python -m flask trial migrate-all
unset DATABASE_URL DATA_ENCRYPTION_KEY
```
Expected: for each trial a line `→ test (t_test)` followed by `Encryption: encrypted rows in …`
(or `all data already encrypted`), and finally `All trial schemas are up to date.`

Each paying customer (repeat per customer, with **their** URL and key):
```bash
export DATABASE_URL="PASTE_CUSTOMER_DIRECT_URL_HERE"
export DATA_ENCRYPTION_KEY="PASTE_CUSTOMER_KEY_HERE"
python -m flask db upgrade && python -m flask bootstrap
unset DATABASE_URL DATA_ENCRYPTION_KEY
```

**Step 6: check.** Open each site, log in, and open a quotation and the dashboard: everything
should look exactly as before. Running a step 5 block again is safe; it then prints
`Encryption: all data already encrypted.`

If a command prints an error, see the encryption rows in section 10 (Troubleshooting).

#### New projects from now on
Nothing extra beyond the normal setup: section 2 shows how to create the key, and sections 3b,
3c and 6 list `DATA_ENCRYPTION_KEY` with the other env vars.

#### Rotating an encryption key (only if a key may have leaked)
1. Create a new key (step 2 above) and save it in your password manager **without deleting the old one**.
2. In Vercel set `DATA_ENCRYPTION_KEY` to `NEW_KEY,OLD_KEY` (new first, a comma, no spaces) and redeploy.
New data uses the new key, and old data still reads. Keep the old key in the list: existing rows
aren't re-encrypted with the new key automatically yet.

### 3f. Operator console (`ops.quote-room.co.in`)

A private web page to manage trials with buttons: see new trial requests, create a trial from a
request (address, admin login and a ready-to-send WhatsApp message; the company name, city and email from the
request, editable before you press Create, and their phone are filled in as their company details, so their
quotations carry their name from the start, and they can correct the name once in Settings), extend, reset the admin
password, unlock company details and delete. It runs as its **own** Vercel project. Sign-in needs your
password **and** a 6-digit code from an authenticator app. Every action is logged under **Activity**.

**Step 1: move the domain's DNS to Vercel (once).** This lets every new trial address work
automatically. The domain stays registered (and renewed) at GoDaddy; only its DNS moves.
1. In GoDaddy → `quote-room.co.in` → **DNS**, write down any records **you** added (for example a
   Meta verification **TXT** record, or email **MX** records). The A / CNAME records for the website
   don't need copying: Vercel creates those itself.
2. Vercel → **Domains** (top menu, not inside a project) → `quote-room.co.in` → **DNS Records** →
   add the records from step 1 again exactly.
3. On the same Vercel page, note the nameservers it asks for (`ns1.vercel-dns.com`, `ns2.vercel-dns.com`).
4. GoDaddy → `quote-room.co.in` → **DNS → Nameservers → Change Nameservers** → **I'll use my own
   nameservers** → enter both → Save. GoDaddy may warn that its DNS records stop being used: that's expected.
5. Wait until Vercel's Domains page shows the domain using Vercel nameservers (usually under an hour,
   up to 48 h). The sites keep working during the switch.
6. Vercel → `trials` → **Settings → Domains → Add** → `*.quote-room.co.in` → Connect to Production.
   From now on new trials need **no** domain or GoDaddy step. (`www`, the apex domain and `ops` stay on
   their own projects, because a specific address always wins over the wildcard.)

**Step 2: create the console's password and 2FA key (on your Mac, in the venv).**
```bash
python -m flask console-setup
```
Choose a strong password (12+ characters). It prints a **setup key**: in your authenticator app
(Google Authenticator, Microsoft Authenticator, 1Password, …) tap **+ → Enter a setup key**, account
"QuoteRoom console", type the key, time-based. Then type the 6-digit code the app shows to confirm.
It prints two values, `CONSOLE_PASSWORD_HASH` and `CONSOLE_TOTP_SECRET`. Save the setup key and your
password in your password manager (you need the key to set up a new phone).

**Step 3: create the console project.** Vercel → **Add New → Project** → import
`QuotationsTemplate`, name it `console`. Env vars (Production):

| Name | Value |
|---|---|
| `FLASK_ENV` | `production` |
| `CONSOLE_MODE` | `1` |
| `SECRET_KEY` | new random value (section 2) |
| `DATABASE_URL` | **trials** pooled URL (same as the `trials` project) |
| `DATA_ENCRYPTION_KEY` | **trials** key (same as the `trials` project) |
| `TENANT_BASE_DOMAIN` | `quote-room.co.in` |
| `CONSOLE_PASSWORD_HASH`, `CONSOLE_TOTP_SECRET` | from step 2 |
| `LEADS_DATABASE_URL` | **demo** pooled URL (same as `quotations-template`), so trial requests show up |
| `LEADS_DATA_ENCRYPTION_KEY` | **demo** key (same as `quotations-template`) |
| `MARKETING_PRODUCT_NAME` | `QuoteRoom` (used in the welcome message) |
| `CONSOLE_SENDER_NAME` | optional: your first name in follow-up messages (default `Harshith`) |

Don't set `TENANT_MODE`, `MARKETING_SITE` or `DEMO_MODE` here. Region **Singapore (sin1)**. In
**Settings → Functions**, make sure **Max Duration** is at least **30 seconds** (creating a trial
builds its tables). Deploy.

**Step 4: its address.** `console` → **Settings → Domains → Add** → `ops.quote-room.co.in`.
(With Vercel DNS from step 1 there's nothing to do in GoDaddy.) Open https://ops.quote-room.co.in and
sign in. Bookmark it on your phone.

**Security notes**
- 5 wrong sign-ins within 15 minutes lock sign-in for 15 minutes (for everyone, including you).
- Each 6-digit code works once. Sessions last 12 hours.
- Changing `CONSOLE_PASSWORD_HASH` or `CONSOLE_TOTP_SECRET` in Vercel (and redeploying) signs out every
  session: do this if you lose your phone. Run `console-setup` again for new values.
- Check **Activity** now and then: unknown sign-ins or failed attempts from strange IPs mean someone found
  the address. Change the password and 2FA key if so.

### 3g. Paying customers in the console (one-time setup)

> **Superseded by section 3h:** paying customers' databases are created in the **`trials`** Neon project. The separate
> `customers` project below was never used, and is now the **QA** database (section 3i).

Each paying customer gets **their own database and login** inside one shared Neon project called
`customers` (their login can open only their own database), **their own Vercel project** (`qr-NAME`) with
their own keys, and their address `NAME.quote-room.co.in`. The console's **Customers** page creates all of
that with one button, and its **Updates** page updates every database before you ship.

1. **Neon project for customers.** Neon → **New project** → name `customers`, region **AWS Asia Pacific
   (Singapore)**. Open **Connect**, turn **Connection pooling OFF**, and copy the connection string
   (it uses the `neondb_owner` login). Save it in your password manager as "Neon customers admin".
2. **Vercel token.** Vercel → your avatar → **Account Settings → Tokens → Create Token**: name
   `QuoteRoom console`, scope = your team (the one your projects are in), expiration **No expiration**
   (or 1 year, with a calendar reminder). Copy it once; save it in your password manager.
3. **Team ID.** Vercel → the team switcher (top left) → **Settings → General** → copy **Team ID**
   (starts with `team_`).
4. **Vault key** (the console encrypts each customer's database link and keys with it). Create a new key
   with the DATA_ENCRYPTION_KEY command in section 2 and save it in your password manager as
   "QuoteRoom console vault key". Without it the console can't open its customer records (the customers'
   apps keep working).
5. Vercel → the **console** project → **Settings → Environment Variables** (Production) → add:

   | Name | Value |
   |---|---|
   | `CUSTOMERS_ADMIN_DATABASE_URL` | from step 1 (direct, pooling OFF) |
   | `VERCEL_TOKEN` | from step 2 |
   | `VERCEL_TEAM_ID` | from step 3 |
   | `VERCEL_TRIALS_PROJECT` | the trials project's Vercel name, e.g. `quotations-template-sg2v` (lets the console move a trial address that was added to it by hand) |
   | `CONSOLE_VAULT_KEY` | from step 4 |
   | `SUPPORT_WHATSAPP` | your number, digits only (passed on to every customer app) |
   | `VERCEL_GIT_REPO` | `harshith2608/QuotationsTemplate` (optional; this is the default) |

   Also set **Settings → Functions → Max Duration** to **60** seconds. Then **Deployments → ⋯ → Redeploy**.
6. Open the console's **Customers** page: when the yellow "Not set up yet" box is gone, it's ready.

**Only for real paying customers:** upgrade Vercel to **Pro** first (section 6, step 0). Testing with a
made-up customer on Hobby is fine; delete it afterwards.

### 3h. Automatic: self-serve trials, payment in the app, moving to their own database (one-time setup)

How it works once set up:
1. An interior designer or furniture works asks for a trial on the website → **"Set up my app now"** → on the
   console's public page `/start` they confirm their firm name (the address comes from it) and choose a password → their app opens straight away (a
   ready-made trial is renamed for them). Everyone sets up their own, "Other" too. You see every new trial on the dashboard,
   linked to the request, with the WhatsApp follow-ups.
2. In their app, the admin taps **Choose a plan** (or **Renew**) → starts the monthly autopay (₹599) or pays ₹5,999 for 12 months by Razorpay → the plan is
   active at once (a trial's paid plan starts when the trial ends) → receipt (not a GST invoice).
   **Buying straight from the website:** the pricing cards' **Choose Monthly / Choose 12 months** open the same
   short form (any business), then `/start?plan=…` (firm name, login, password: **Create my app and pay**) → the app
   is made and they go straight to a Razorpay payment link for that plan → back on `/start/paid`, which adds the plan
   to their app at once (their 7 trial days are kept on top). Closed the page before paying? The same link opens
   **Pay ₹…** again (same payment link, valid 6 days), or they use the trial first. The request shows "buying 6m/1y"
   in its source; the payment shows under **Payments** (Paid by: website). Until `AUTO_TRIALS`, `SIGNUP_URL` and
   `SIGNUP_SECRET` are set on the website, the plan buttons open WhatsApp as before.
3. Razorpay tells the console (webhook) → the console moves the paid trial into **its own database** (with its own
   encryption key) in a few seconds. Same address, same login, the same shared app ("shared hosting"). You see it
   under **Payments** and **Customers**. A daily task (03:00 UTC) catches anything left over.

Setup (do it with Razorpay **test** keys first, then switch to live keys):

1. **Customer databases in the trials Neon project.** Neon → the trials project → **Connect**, connection pooling
   **OFF**, copy the direct URL (`neondb_owner`). Console project → set `CUSTOMERS_ADMIN_DATABASE_URL` to it (this
   replaces the separate `customers` project of section 3g; each customer still gets its own database and login).
2. **Vault key on both apps.** `CONSOLE_VAULT_KEY` (section 3g step 4) must be set on the **console** and on the
   **trials** project too (the same value): the trials app uses it to open each paying customer's database.
   Then set `SHARED_HOSTING=1` on the console: only then does it offer (and use) the shared app for new customers
   and paid trials. Until then "own app" stays the default, as before.
3. **Razorpay keys** (Razorpay Dashboard → **Account & Settings → API Keys**). On the **trials** project **and the
   console** set `PLATFORM_RAZORPAY_KEY_ID` and `PLATFORM_RAZORPAY_KEY_SECRET` (the console uses them for payment links),
   plus on both what the receipt shows:
   `PLATFORM_LEGAL_NAME` (e.g. "QuoteRoom (Harshith Pola)"), `PLATFORM_ADDRESS`, `PLATFORM_EMAIL`, `PLATFORM_PHONE`.
   Prices default to ₹599 a month / ₹5,999 a year (`PLAN_PRICE_1M`, `PLAN_PRICE_1Y` to change), ₹749 / ₹7,499 with AI
   (`PLAN_PRICE_6M_AI`, `PLAN_PRICE_1Y_AI`) and ₹99 for 40 AI uses (`AI_ADDON_PRICE`). Without the keys, the plan buttons
   keep opening WhatsApp to you, as before.
4. **Razorpay webhook** (Razorpay → **Account & Settings → Webhooks → Add new webhook**): URL
   `https://ops.quote-room.co.in/billing/razorpay-webhook`, a secret you generate (`python -c "import secrets;
   print(secrets.token_hex(24))"`), events **order.paid**, **payment_link.paid** and, for the monthly autopay, **subscription.activated**,
   **subscription.charged**, **subscription.pending**, **subscription.halted**, **subscription.cancelled** and
   **subscription.completed**. (Razorpay → **Subscriptions** must be on: it is, with UPI Autopay and cards; the app
   creates the monthly plans itself, so don't make plans in the dashboard.) Console project → `PLATFORM_RAZORPAY_WEBHOOK_SECRET` = that secret.
   (`AUTO_MOVE_PAID_TRIALS=0` if you'd rather press **Move now** on Payments yourself.)
5. **Self-serve trials.** Generate another secret the same way. Set `SIGNUP_SECRET` to it on the **console** and on the
   **website** project (`quotations-template`). On the website also set `AUTO_TRIALS=1` and
   `SIGNUP_URL=https://ops.quote-room.co.in`. Optional bot check: Cloudflare → **Turnstile → Add site**
   (`ops.quote-room.co.in`, Managed) → console `TURNSTILE_SITE_KEY` and `TURNSTILE_SECRET_KEY`.
   `SPARE_TRIALS` (default 3) = how many ready-made trials to keep.
6. **Daily task.** Console project → `CRON_SECRET` = a third generated secret (Vercel sends it to the daily task).
6b. **Emails from hello@quote-room.co.in** (GoDaddy email; DNS: MX/SPF/DKIM on `secureserver.net`): on the **website**,
   **trials** and **console** projects set `PLATFORM_SMTP_HOST=smtpout.secureserver.net` (or the outgoing server shown in
   the GoDaddy email dashboard), `PLATFORM_SMTP_PORT=465`, `PLATFORM_SMTP_USER=hello@quote-room.co.in`,
   `PLATFORM_SMTP_PASSWORD` (the mailbox password; type it in Vercel only). Optional `OPERATOR_EMAIL` (who gets the
   "Payment:" notes; default hello@). With email set up:
   - the website shows **Set up my app now** straight away and **emails a copy** of the link, so they can find it later;
   - every payment sends "Payment received" with the receipt to the business, and a note to you;
   - the daily task emails "trial ends in 2 days / has ended" and "plan ends in 15 / 3 days / has ended", once each,
     with the link to Choose a plan.
   DNS (checked 24 Oct 2026): SPF `include:secureserver.net -all`, DKIM `secureserver1/2._domainkey`, DMARC `p=reject`,
   all in place. Keep DKIM switched on in the email admin. Because DMARC rejects anything not sent through GoDaddy, any
   other service that should send as @quote-room.co.in must be added to SPF first.
7. **Time limits.** On the console **and** the trials project: **Settings → Functions → Max Duration → 60**.
8. Redeploy the console, trials and website projects. Console → dashboard → **Self-serve trials → Make more** once.
9. **Test end to end (test keys):** request a trial on the website as an interior designer → set up the app →
   Choose a plan → pay with Razorpay's test card (`4111 1111 1111 1111`, any future date, any CVV) or test UPI
   (`success@razorpay`) → thank-you page and receipt → within a minute the console's **Payments** shows it and
   **Customers** shows the business on the shared app. Then switch steps 3–4 to **live** keys (and a live-mode webhook).

Vercel **Pro** is needed before the first real payment (section 6, step 0).

---

### 3i. QA: a copy to test on before it goes live (one-time setup, ≈45 minutes)

Every Vercel project builds from `main`, so a merge goes straight to the website, every trial and every customer.
QA is a second, separate copy built from the **`dev`** branch, on its **own empty database**: every push to `dev`
updates it, you test there, and only then is `dev` merged into `main`.

| QA piece | Vercel project (new) | Address | Database |
|---|---|---|---|
| Trials app | `qa-trials` | `NAME.qa.quote-room.co.in` | new Neon project `qa` |
| Console | `qa-console` | `ops.qa.quote-room.co.in` | the same `qa` database |
| Website + demo (optional) | `qa-www` | `qa.quote-room.co.in` | new Neon project `qa-demo` |

**Never copy real data into QA**, and never give a QA project a live URL, key or secret. QA has its own database,
keys, console password and 2FA key. Every QA page asks for the **QA key** first (`QA_ACCESS_KEY`: you enter it once
per browser, and it opens every QA address), shows an orange **QA** label (bottom left) and is hidden from search
engines (`QA_MODE=1`). Without `QA_ACCESS_KEY` set, QA stays closed to everyone.

**Step 1: databases (Neon).** The QA database is the Neon project **`qa`**: the old `customers` project of section
3g, renamed (it was never used: paying customers' databases are in `trials`, section 3h). Region **AWS Asia Pacific
(Singapore)**. Its pooled and direct URLs are in the password manager as "QA – pooled URL" / "QA – direct URL".
(For the website: a second project `qa-demo`, the same way.)

**Step 2: keys (on your Mac).** First bring the Mac's libraries up to date (`python -m pip install -r
requirements.txt` in the venv: an old venv fails with "No module named 'pydantic'"). Then make a new `SECRET_KEY` for each QA project and **one** `DATA_ENCRYPTION_KEY` for the
`qa` database (section 2). Run `python -m flask console-setup --no-2fa` for a separate QA console password (QA signs
in with the password alone, behind the QA key; the live console always needs 2FA). Make the **QA key** too, the same way as a
`SECRET_KEY` (section 2), and save it in your password manager as "QA key": the same key goes on every QA project.

**Step 3: the QA trials app.** Vercel → **Create New → Project** → import `QuotationsTemplate`, name it `qa-trials`,
add the env vars below and **Deploy**. That first deployment is of `main`: cancel it (or let it end as **Canceled**,
"Ignored Build Step"). Then **Settings → Environments → Production → Branch Tracking** (older screens: **Settings →
Git → Production Branch**) → `dev`, and **Deployments → Create Deployment** → branch `dev`. Env vars (Production):

| Name | Value |
|---|---|
| `FLASK_ENV` | `production` |
| `QA_MODE` | `1` |
| `DEPLOY_BRANCH` | `dev` (so it builds `dev`; the live projects skip it) |
| `QA_ACCESS_KEY` | the QA key (step 2) |
| `QA_COOKIE_DOMAIN` | `qa.quote-room.co.in` (one key entry opens every QA address) |
| `SECRET_KEY` | new (step 2) |
| `DATA_ENCRYPTION_KEY` | the QA key (step 2) |
| `DATABASE_URL` | `qa` **pooled** URL |
| `TENANT_MODE` | `1` |
| `TENANT_BASE_DOMAIN` | `qa.quote-room.co.in` |
| `SUPPORT_WHATSAPP` | your number, digits only |
| `ANTHROPIC_API_KEY` | optional, to test the AI helpers (the same key is fine: it's only billed when used) |

Don't set `CRON_SECRET` (QA sends no reminders), `MARKETING_SITE`, `DEMO_MODE`, live Razorpay keys or mail settings.
Region **Singapore (sin1)**, then deploy. **Settings → Domains → Add** → `*.qa.quote-room.co.in`.

**Step 4: the QA console.** Same again, name `qa-console`, **Production Branch** `dev`, env vars as the live console
(section 3f) with these differences:

| Name | Value |
|---|---|
| `QA_MODE` / `DEPLOY_BRANCH` | `1` / `dev` |
| `QA_ACCESS_KEY` / `QA_COOKIE_DOMAIN` | the QA key / `qa.quote-room.co.in` (as `qa-trials`) |
| `DATABASE_URL`, `DATA_ENCRYPTION_KEY` | the **QA** ones (as `qa-trials`) |
| `TENANT_BASE_DOMAIN` | `qa.quote-room.co.in` |
| `CONSOLE_PASSWORD_HASH` | the **QA** one (step 2). No `CONSOLE_TOTP_SECRET`: QA signs in with the password alone |
| `CUSTOMERS_ADMIN_DATABASE_URL` | optional: the `qa` **direct** URL, to test converting a trial |
| `LEADS_DATABASE_URL`, `LEADS_DATA_ENCRYPTION_KEY` | only with the QA website: the `qa-demo` pooled URL and its key. **Never the live demo's** (real people's requests) |

Leave out every mail, Razorpay and `SIGNUP_*` setting unless you're testing that, and then use **test** keys only.
Functions **Max Duration** at least 30 seconds. **Settings → Domains → Add** → `ops.qa.quote-room.co.in`.

**Step 5 (optional): the QA website.** `qa-www`, Production Branch `dev`, env vars as the live website (section 3b)
with `QA_MODE=1`, `DEPLOY_BRANCH=dev`, `QA_ACCESS_KEY` and `QA_COOKIE_DOMAIN` as above, the `qa-demo` URL and a
new key, **no** `META_PIXEL_ID`, `GOOGLE_ADS_*` or
`CRON_SECRET` (QA visits must never reach the ads). Domain `qa.quote-room.co.in`. Once: from your Mac, with the
`qa-demo` **direct** URL, `python -m flask db upgrade && python -m flask seed-demo`.

**Step 6: check it.** Push anything to `dev` (or **Redeploy** each QA project). Open `https://ops.qa.quote-room.co.in`:
it asks for the QA key first. Then sign in with the QA console password, create a trial (e.g. `test1`) and open `https://test1.qa.quote-room.co.in`.
You should see the orange **QA** label. The live projects show the `dev` push as **Canceled** ("Ignored Build Step"):
that's expected.

To lock everyone out (e.g. a key shared by mistake), change `QA_ACCESS_KEY` on every QA project and **Redeploy**.

**Using it** (section 7): I push to `dev` → QA updates in a few minutes → you try it on QA → you say "merge" →
`main` → live. A database change is rehearsed on QA first: QA console → **Updates → Update all** runs the `dev`
code's update on the QA database, before any real one. Delete QA trials whenever you like; nothing in QA matters.

## 4. Plans: 7-day free trial → 6 or 12 months

Prices (launch prices from Nov 2026): **₹599 a month by autopay · ₹5,999 for 12 months** (2 months free); with AI
(100 AI uses a month instead of 20) **₹749 a month · ₹7,499 a year**; 40 more AI uses ₹99. The 6-month plans are no
longer sold (those who have one keep it). No GST added (not GST-registered for now; check with your CA as revenue
grows). The monthly plan renews by autopay until cancelled (in their app or their UPI app); the 12-month plan never
renews by itself. No refunds (the trial is free).

What the app does by itself:
- Trial: "Free trial ends in N days" banner for admins all week.
- Paid: reminder banner for admins in the last 15 days.
- After the end: paid plans get 7 days' grace (full access, red banner for everyone); trials go
  read-only immediately.
- Read-only: sign-in, viewing and PDFs work; nothing can be created or changed. The banner shows the
  **deletion date = end date + 30 days** and that they'll lose access to the website.
- Every banner has a Renew / Subscribe button that opens WhatsApp to you with the customer's
  company, app address and plan filled in.

**Your job:** when a paying customer renews, extend their plan; when a deletion date passes, delete.

Paying customer (their own database, direct URL):
```bash
export DATABASE_URL="PASTE_CUSTOMER_DIRECT_URL_HERE"
python -m flask plan status
python -m flask plan extend 1y        # or 6m. On time → adds to the current end date; late → starts today
unset DATABASE_URL
```
`python -m flask plan set --plan 6m --start 2026-10-05` sets dates explicitly if ever needed.
Trials use `trial extend` instead (section 5).

---

## 5. Free trials

> **Use the operator console** (https://ops.quote-room.co.in, section 3f) for everything in this
> section: new requests, creating, extending and deleting trials are buttons there. The terminal
> commands below still work and are kept for reference.

### Tutorial videos on the website
The website's **Tutorials** page (and its header link) shows the videos listed in the console under
**Tutorials**. They're stored in the demo database, so the console needs `LEADS_DATABASE_URL` (already set).
1. Upload the video to YouTube (Public or Unlisted).
2. Console → **Tutorials** → **Add a tutorial**: title, length, one line on what it shows, the YouTube link.
   Or edit an existing one and paste its link. Tick **Show on the site** → Save.
3. It's on www.quote-room.co.in/tutorials within a minute (no deploy). Use ↑ Up / ↓ Down to change the order:
   the first video is the big one at the top. **Remove** only takes it off the site; it stays on YouTube.
- A video without a link, or with **Show** unticked, isn't shown. No shown videos → no Tutorials page or link.
- The list is marketing-only: it isn't copied into customers' databases.
- While at least one video is on the site, the console's welcome messages (new trial, new customer) include
  "New here? Short setup videos …: www.quote-room.co.in/tutorials".

### New trial requests (check daily)
Every "Start free trial" button on the website opens a short form (name, mobile, business type).
To see who asked:
1. Open **https://www.quote-room.co.in/leads** (bookmark it). Your browser asks to sign in:
   any username, password = `LEADS_PASSWORD` from the `quotations-template` Vercel project.
2. Each request shows when it came in (IST), the name, number, business and which ad or page it
   came from. Tap **WhatsApp** to message them, then start their trial as below.
   **Download CSV** gives you the whole list.
- Serious people may also tap "Skip the wait" and message you on WhatsApp straight away, with
  their name and business already in the message.
- Requests are encrypted, survive the nightly demo reset, and are deleted automatically after 12 months.
- For ads, link to **https://www.quote-room.co.in/free-trial?utm_source=facebook&utm_campaign=CAMPAIGN_NAME**
  so the "Source" column shows which campaign each request came from.

### Start a trial (≈5 minutes)
Pick their name: lowercase letters, numbers, single hyphens, e.g. `acme`.

1. Create it (trials **direct** URL):
   ```bash
   export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
   export DATA_ENCRYPTION_KEY="PASTE_TRIALS_KEY_HERE"
   python -m flask trial create acme
   unset DATABASE_URL DATA_ENCRYPTION_KEY
   ```
   It asks you to **choose a password for the trial's `admin` login** (not the database password;
   at least 8 characters). **Nothing shows on screen while typing**; type it, Enter, then again to
   confirm. Success ends with `Trial "acme" is ready. 7-day trial ends …`.
2. **Vercel** → `trials` → **Settings → Domains → Add** → `acme.quote-room.co.in` → Connect to
   Production. To see the CNAME value: if the domain is open in edit mode click **Cancel**, then
   click **"Show DNS configuration"** next to *Invalid Configuration*.
3. **GoDaddy** → `quote-room.co.in` → **DNS → Add New Record** → Type **CNAME**, Name `acme`,
   Value = what Vercel shows (without the final dot). Save.
   (`cname.vercel-dns.com` also works if Vercel shows none.)
4. Vercel → **Refresh** → *Generating SSL Certificate* → **Valid Configuration** (usually 1–10 minutes).
5. Send the customer: `https://acme.quote-room.co.in`, username `admin`, the password. Save all three
   in your password manager.

### See trials, give more time
```bash
export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
python -m flask trial list                # every trial: plan, end date, state, deletion date
python -m flask trial extend acme 7d      # e.g. while negotiating
unset DATABASE_URL
```

### Follow up on WhatsApp
Each trial's page in the console (or **WhatsApp** on the dashboard) has a **Message on WhatsApp** card: the
business's name and number from their trial request, a draft picked for where they are (not signed in yet, help with
rates, make a real quotation, quiet for a while, trial ending with the plan prices, trial ended), or your own text.
**Open in WhatsApp** opens your own WhatsApp with the message ready; check it and press send. Nothing is sent by the
console. Suggested rhythm: day 1, day 3, two days before the end, the day it ends.

### Setting up a firm: how they price, and their own starting quotations
Every business makes one choice, **how they price** (Settings → Pricing, also a setup guide step; or on their console
page → Features):
- **By material**: a rate per sqft for each material and work type, sizes on each item, fittings from a price list
  (modular / carpentry firms).
  One-off work (accent wall, pooja civil works, debris removal) is a **Lump sum**: Add item → Lump sum, one amount
  with a description, saved for next time and listed in Admin → Rates → Lump sums.
- **By item**: each item with its own rate, description and unit (wardrobe per sqft, side table per piece, 3D design
  lump sum), printed as a BOQ (turnkey firms). They only see items and rates, not materials or plywood.
  **Finishes** (optional, Admin → Rates → Finishes): when the same item costs more in another finish (laminate base,
  acrylic / veneer / membrane +25%). The ticked items get a Finish choice on the quotation; the rate changes by itself
  and prints as "Wardrobe (Acrylic finish)". The firm can change the % or add finishes there any time.

**Photos on items** (console → their page → Features → **Turn photos on**; off by default): a small "Photo" button
under every item on the quotation form, for a reference image (a sofa, a chair, a wardrobe design). It prints in a
Photo column of the PDF and shows on the quotation page and the customer's link. Needs "Update all" once after the
update that added it.

**Your cost on each item** (console → their page → Features → **Turn "Your cost" on**; off by default): for a firm
that charges each customer differently. A "Your cost" box under every item on the quotation form (per sqft / sq m for
a measured item, per unit for the rest): they see the cost and profit of each line and of the whole quotation as they
quote, and the quotation page's Estimated profit uses it. An empty box uses Admin → Costs & profit. Admins always see
it; the admin ticks which staff can too (Admin → Costs & profit → "Your cost on each item while quoting"). Never
printed, never on the customer's link, WhatsApp or a revision. Needs "Update all" once after the update that added it.

**Presentation pages** (console → their page → Features → **Turn presentation pages on**; off by default): their
quotation PDF opens with a title page (logo, firm name and tagline, then "Quotation for" the client, quotation no.,
date) and their **About us**, then the quotation and terms, and ends with **Next steps** and the thank-you note. They
write About us and Next steps in Settings → Quotation PDFs, in a rich text editor (headings, bold / italic / underline,
font colour, alignment, bullet and numbered lists: printed on the PDF as they see it); a price list file can set them
too as plain text (`"settings":
{"about_us": …, "next_steps": …}` and `"options": {"presentation": true}`).

**GST on quotations** (console → their page → Features → choose the rate → **Turn GST on**; off by default): their
quotations show Total, GST @ rate and the grand total with GST (page, PDFs, customer's link, WhatsApp). What the
customer owes includes GST, and a new invoice adds GST on the quoted prices at that rate. Prices stay without GST.

When a firm shares its old quotations, have them written into a `.json` price list (format at the top of
`app/price_list.py`): how they price, their items and rates (or materials, rates and fittings), one or more starting
quotations (e.g. "2 BHK turnkey") and their notes and payment terms. Upload it with **Load price list** on that firm's
page: it goes into that business only. New Quotation then offers their starting quotations first: every room and item
filled in, they type the sizes and remove what that home doesn't need. Keep the file out of the repository: it is the
firm's business data. Firms can also save any quotation as a starting quotation themselves (Save as template).
The same file (or one with only `"quotations"`) can also bring in quotations they already sent, as real quotations
with every line, unit and rate (the total is checked against their sheet). Loading it again doesn't add them twice. Their
sheets often have no customer mobile number: they add it when they next edit the quotation.

### Trials book a set-up call with you (console → Features → Call bookings)

Every trial sees **Get your rates set up for you** on its quotations and at the end of the guided setup: **Book a free
call**, 10 minutes on WhatsApp, where you can share your screen from your laptop (they pick a free half-hour slot, at least an hour ahead, up to a week) or **Chat on WhatsApp** (to
`SUPPORT_WHATSAPP`, the message saying who they are). A booking lands on the console's **Schedule**, marks the trial
hot, and emails you (with email set up). Set your free times on **Features → Call bookings**, India time, one line a
day (`09:00-10:15, 12:00-20:00`; empty = off). Until saved: weekdays not 10:15–12:00, Wednesday and Thursday only from
18:30, Saturday and Sunday 9:00–20:00. **Block a day or a time** on the same card (a day off, a site visit): trials stop
seeing those slots within a minute; **Unblock** puts them back.

**Book a call with us (the website).** Visitors who aren't a trial yet book the same way: a band before Pricing, a line
under the plans and a link in the live demo open the console's public page `/call` (`SIGNUP_URL` + `/call`): day, time,
name, WhatsApp number, company and business. It's saved as a **trial request** (source "Booked a call: …"), goes on the
**Schedule** with their name and number, and emails you. The same hours and blocks apply. Optional on the console:
`MARKETING_WHATSAPP` (adds "Rather chat? WhatsApp us" there) and, on the QA console only, `MARKETING_SITE_URL` =
`https://qa.quote-room.co.in` (its "Try the live demo" link).

### Following up trials (console → Follow-ups)
Every running trial has a stage, worked out from its own data: **not signed in → no company details → no quotation yet →
quoting → ending soon → ended**. Follow-ups shows how many are at each stage and who's **due today** (not messaged about
that stage for a couple of days; a quoting one only once it has gone quiet; not snoozed or marked not interested). Press
**Start: one after another**: each trial comes up with the right message (editable) → **Open in WhatsApp** (your own
WhatsApp; it's logged) → **Next**. Snooze, 🔥 hot, not interested and a note are on the same screen and on the trial's page
(which also logs its "Open in WhatsApp" and has **Log a call**). The daily task also emails the early stages once each
(not signed in after a day, no company details after a day, no quotation after two days), from hello@.

### Emails from the console, and who opens them
**Email** (top menu; or ✉️ on a trial's page, a row in Follow-ups, or a new trial request on Trials): write an email
from hello@ with a copy in that mailbox; replies come to hello@. A trial gets the follow-up drafts as emails (to the
company email in their app, else the one on their request); a trial request gets **Set-up link again** (a fresh link,
for someone whose first email got lost) or a hello; the menu's **Email** is a blank one to anyone. Sent to a trial, it is
logged in Follow-ups.
Every email the platform sends (the website's set-up link, the stage emails, yours) shows whether it was **opened** (their
mail app loaded its images: most do; some never do, Apple Mail does for everyone) and whether a **link was clicked**
(certain; for the set-up email, the click is opening the set-up page). See it on Trials (each new request: email not
opened / opened / opened the set-up link), on the trial's page, on the Email page and as totals on Follow-ups. A new
request whose email isn't opened after a day: WhatsApp them, or **Email → Set-up link again**.
The emails' links and the open image go through the console's address: `CONSOLE_URL` (console project, e.g.
`https://ops.quote-room.co.in`) is optional but best set; otherwise the address it is visited on is used.

### Messages (console → Messages)
Every WhatsApp draft and email the console and the apps use, in one place: the follow-ups (WhatsApp, and the same text
as an email with its subject), "trial is ready" / "app is ready" / "thank you for subscribing", the trial request
drafts, the automatic emails (stage emails and plan reminders), the payment link text and the "Payment received" email
with the receipt. Change the wording and **Save**; **Reset to original** goes back. Placeholders like `{name}` are
filled in for each person; a misspelt one isn't saved. Not here: the website's own set-up link email.

### Bring your old quotation (AI import)

A firm's admin uploads a quotation it has sent before (PDF with text, or Excel .xlsx; scans are refused) → the AI
(Claude Haiku, Anthropic API) reads its sections, items, sizes, units, quantities and rates → they check every line
(the page warns when the lines don't add up to the file's total) → **Looks right, set up my app** loads it like the
console's Load price list: their items and rates (priced by item), a starting quotation named after the job, their
payment terms and notes (only if they had none), GST if chosen, and the quotation rebuilt (named "… (your old
quotation)", with no customer details). About ₹0.10–0.50 a file. 5 imports in a trial, 20 a month on a plan.

**One switch for everyone:** console → **Features** → **Bring your old quotation (AI)** → Turn on / Turn off. It takes
effect in every trial and shared-hosting customer within a minute; the card lists the recent imports (business,
result, lines, cost). It also needs, once, on the **trials** project in Vercel: `ANTHROPIC_API_KEY` = your Anthropic
API key (console.anthropic.com → API keys; set a monthly spend limit there too), then redeploy. Without the key the
switch has no effect. Customers with their own Vercel app get it only with `AI_IMPORT=1` and the key on their
project. It's always off in the public demo.

### AI helpers on quotations (Draft from a message, Check before sending)

- **Draft from a message:** on the new quotation form, the firm pastes a customer's WhatsApp message or its site
  notes; the form is filled in with **its own** items, materials, fittings and lines. The AI only picks items, sizes
  and quantities: every rate comes from the firm's rates. Sizes that weren't given are left highlighted to fill in,
  and it lists questions to ask the customer. One AI use.
- **Draft from photos of site notes** (its own switch): on the same page, up to 3 photos of handwritten notebook
  pages (shrunk on the phone, turned upright, read, never stored; shown small next to the draft for checking).
  Each photo is one AI use. A one-page draft used about 4,800 tokens in and 2,200 out in testing.
- **Check before sending:** a button on each quotation. Exact checks (no size or quantity, a rate different from the
  firm's own, a bigger discount than usual, the same line twice) plus the AI's (what such rooms usually need, sizes
  that look wrong, an item in the wrong room, spelling). The customer's name and number aren't sent. One AI use.
  If the AI can't answer, the exact checks still show (and nothing is counted).

**A switch each, off until you turn it on:** console → **Features** → **AI helpers on quotations** → Turn on / Turn off.
Takes effect for every trial and shared-hosting customer within a minute. Uses the same `ANTHROPIC_API_KEY` as Bring
your old quotation (without it they stay off); calls are listed in that card's recent imports (kind draft / check).
About ₹0.10–1.50 a call. Own-app customers: `AI_DRAFT=1` / `AI_PHOTOS=1` / `AI_CHECK=1` with the key. Always off in the public demo.

**One allowance of AI uses per business, for all three:** 10 in the free trial (in all), **20 a month** on the 6- or
12-month plan, **100 a month** on a plan with AI. Bring your old quotation keeps its own limit. When they run out:
- a trial is told to choose a plan;
- a paid plan can buy **40 more for ₹99** on **Your plan** (Razorpay, receipt by email; kept until used, the month's
  own uses go first). It's a payment like any other under Payments, but it never adds plan days or moves a trial.
Change the numbers with `AI_USES_TRIAL`, `AI_USES_MONTH`, `AI_USES_MONTH_AI` and the add-on price with
`AI_ADDON_PRICE` (trials project). The website shows the plans with AI only once `AI_PLANS=1` is set on the
**website** project: set it when you turn the AI helpers on, so nobody buys AI they can't use yet.

### Assistant (AI chat, paying customers only)

An **Ask** button on every page: how to do something (from the Help manual), and questions about their own quotations
and rates. It also prepares a new quotation from what they type: a button opens the form filled in at their own rates
(Draft from a message, even with that helper's switch off; one AI use), and they check and save. Asked for a quotation without the items, it offers their templates as buttons (no
AI use). On an open quotation form it fills in what it's told (customer, lines,
discount) straight on the form, unsaved. It prepares changes too: to a saved quotation (opens its edit form with them in, to save), and for admins to
rates and some settings (terms, validity, number format, units, company phone, email, address, tagline) on a card with old
and new values and an Apply button. For admins it also records a payment received
on a saved quotation: a card with the balance before and after, and a Record payment button (once only). "Save it" on an open form
shows a Save button. Never users, who sees rates, bank details, company name, GSTIN or logo. Staff get only the quotations and rates they're allowed to see; customers' phone
numbers, emails and addresses are never sent to the AI; the chat isn't stored. Never on a free trial, the public demo
or a plan that has ended.

- **On / off for everyone:** console → **Features** → **Assistant** → Turn on. Off until then. Same `ANTHROPIC_API_KEY`.
- **For one customer:** the customer's page → **Assistant (AI chat)**. Use it to try it with one customer while Features
  is off (they keep it when Features is turned off), or to turn it off for one while it's on for everyone. Turning it on
  in Features again turns it on for all, including those.
- **Limits:** 30 messages a month, 150 on a plan with AI; change them on the same card. Then bought AI uses are used:
  each is 3 more messages, so 40 for ₹99 is 120 messages.
- Own-app customers: `ASSISTANT=1`, `ASSISTANT_MONTH`, `ASSISTANT_MONTH_AI`.
- Calls are in the recent imports (kind assistant) with their tokens, without what was asked.

### Material list

Each quotation gets a **Material list** button: everything to buy for the job, with wastage, by group (Wood, Hardware,
Electrical, Paint, Other: the firm's own), to copy or send on WhatsApp to each supplier. Board, laminate, edge banding
and so on come from the firm's rules (Admin → Rates → **Material rules**; the starting numbers are estimates); fittings
and BOQ lines go on as they are. No prices on it.

**One switch for everyone, off until you turn it on:** console → **Features** → **Material list** → Turn on / Turn off.
It takes effect in every trial and shared-hosting customer within a minute; turning it off hides it everywhere (lists
and rules already made are kept). It needs the database update (Updates → **Update all**) first. A customer with their
own Vercel app, or the demo site, gets it only with `MATERIAL_LIST=1` on that project (then redeploy).

### Trial → paying customer
**Automatic (section 3h):** the admin pays in their app; the console moves them to their own database by itself. Nothing to do but send a thank-you.

**Payment link (section 3h):** on the trial's console page → **Payment link** → plan → **Make payment link** → **Send on
WhatsApp** (opens your WhatsApp with the message) and/or **Send by email**. When they pay, the same happens as above.
If they ask for an invoice before paying: on the payment link's page → **Proforma invoice** → their business name (and
address) → **Download proforma invoice (PDF)**, and send it with the link. It shows the plan, the amount and the link,
and says in plain words that it is not a GST invoice (you're not registered under GST: no GST charged, no GST credit).
Their payment receipt is emailed automatically once they pay: to the email on the payment link, else the payer's
email from Razorpay, else the email in their app, with a copy in hello@. **Payments → Email receipt** sends it again
(to the address typed, or theirs).

**Paid you directly** (UPI to you, bank transfer, cash): console → **Payments → Record a payment** → business, plan,
amount, how they paid, date and reference → **Record payment**. It gets a receipt number like any other payment, adds the
plan to their app (from when their trial or plan ends) and, ticked, emails them the receipt; a paid trial is then moved
to its own database as usual. **Remove** on a row deletes a payment record (e.g. a test payment); it doesn't change their
plan.
Renewals: the same card on a paying customer's page. A **new customer without a trial**: Customers → New paying customer
→ **Send a payment link first**: nothing is made until they pay; then their app is made, the receipt is emailed, and the
customer page shows their login once with the WhatsApp welcome message to send.

**With the console (section 3g):** after the payment arrives, **Customers → New paying customer → Convert a
trial** → choose the trial, type the business name (and WhatsApp number), choose the plan → **Create
customer**. It creates their database and app, copies everything from the trial (logins, settings, logo,
quotations), starts the paid plan, and once the first build is ready (about a minute; the page refreshes
itself) moves the address to their new app. Then send them the ready-made WhatsApp message. Delete the
old trial copy a few days later from **Trials → Manage**. If a step fails, the page shows why: fix it and
press **Retry** (it continues where it stopped).

**Without the console** (manual fallback):
1. **Vercel Pro first** (section 6, step 0) if not done yet.
2. Create their **Neon project** and **Vercel project** exactly as in section 6, steps 1–2.
   Skip section 6 step 3: their data comes from the trial.
3. Create the tables in the new database, then copy the trial into it:
   ```bash
   export DATABASE_URL="PASTE_NEW_CUSTOMER_DIRECT_URL_HERE"
   python -m flask db upgrade
   export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
   export DATA_ENCRYPTION_KEY="PASTE_TRIALS_KEY_HERE"
   python -m flask trial convert acme --to "PASTE_NEW_CUSTOMER_DIRECT_URL_HERE" --plan 1y   # or 6m
   unset DATABASE_URL DATA_ENCRYPTION_KEY
   ```
   It asks for the **customer project's** `DATA_ENCRYPTION_KEY` (the new one you put in their Vercel
   project; nothing shows while typing). It copies everything (logins, settings, logo, quotations),
   re-encrypting it with the customer's own key, and starts their paid plan from today.
   The trial address immediately stops being served by the trials app.
4. **Vercel:** remove `acme.quote-room.co.in` from `trials` → add it to the customer's project.
   **GoDaddy:** edit the `acme` CNAME to the value the customer's project shows. Same address,
   logins and data for the customer.
5. After you've checked their app works:
   ```bash
   export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
   python -m flask trial delete acme
   unset DATABASE_URL
   ```

### Trial didn't convert
After the deletion date shown by `trial list`: run `python -m flask trial delete acme` (trials direct
URL), then remove the domain in Vercel and the CNAME in GoDaddy.

---

## 6. Onboard a paying customer directly (no trial, ≈15 minutes)

> **With the console (section 3g):** **Customers → New paying customer → New (no trial)** → address name,
> business name, WhatsApp number, plan → **Create customer**. The admin password is shown once with a
> ready-to-send WhatsApp message. Step 0 (Vercel Pro) still applies. The manual steps below are the fallback.

### 0. Before the first paying customer: upgrade Vercel to Pro
If the account is still on Hobby, upgrade **before** creating the customer's project
(Vercel → Settings → Billing). Hobby is non-commercial only; one Pro seat covers every project.

### 1. Database (Neon)
New project named after them (e.g. `acme`), region **Singapore**. Save pooled + direct URLs.

### 2. App (Vercel)
**Add New → Project** → import `QuotationsTemplate`, name it `acme`. Env vars:

| Name | Value |
|---|---|
| `FLASK_ENV` | `production` |
| `SECRET_KEY` | new random value |
| `DATA_ENCRYPTION_KEY` | new key (section 2) |
| `DATABASE_URL` | their **pooled** URL |
| `SUPPORT_WHATSAPP` | your number, digits only |

Don't set `MARKETING_SITE`, `DEMO_MODE` or `TENANT_MODE`. Region **Singapore (sin1)**. Deploy.

### 3. Tables, admin login and plan (their direct URL)
```bash
export DATABASE_URL="PASTE_CUSTOMER_DIRECT_URL_HERE"
export DATA_ENCRYPTION_KEY="PASTE_CUSTOMER_KEY_HERE"
python -m flask db upgrade
ADMIN_USERNAME=admin ADMIN_PASSWORD="CHOOSE_A_STRONG_PASSWORD" python -m flask bootstrap
python -m flask plan set --plan 1y        # or 6m
unset DATABASE_URL DATA_ENCRYPTION_KEY
```

### 4. Subdomain
Same as section 5 steps 2–4, but in the customer's own Vercel project.

### 5. Hand over
Send `https://acme.quote-room.co.in`, username `admin`, password. Ask them to fill
**Admin → Settings → Company** (name, GSTIN and logo lock after saving), **Admin → Rates** and the
fittings price list, follow the guides in **Payment Settings** (Razorpay) and **Settings → Email**,
and create staff logins in **Admin → Users**.

---

## 7. Shipping an update

> **With the console:** step 3 below is one button: **Updates → Update all** (demo, every trial and every
> customer). It's safe to run any time. The console uses its own deployed code, so it only knows about a
> database change **after** that change has been merged and deployed. Updates built to cope with that
> (the release notes / commit say "safe to update after deploy", e.g. custom materials) go:
> **merge → push → wait for the deploys → Updates → Update all**. For any other database change, update from
> your Mac on the branch **before** merging (steps below).

0. **With QA (section 3i):** every push to `dev` updates QA. Try the change there (and run **Update all** on the QA
   console if it changes the database) before merging.
1. Work on a `dev` branch and run the tests (in the venv; first time: `pip install -r requirements-dev.txt`):
   ```bash
   python -m pytest tests -q
   ```
   Everything should pass (one skipped trials test is normal). Don't ship with a failure.
2. Check whether the update changes the database:
   ```bash
   git diff --stat main..dev -- migrations/versions/
   ```
   **No output** → just merge `dev` into `main` and push. Done.
3. **If it lists files**, migrate every database **before** merging (migrations only add things, so
   the live code keeps working). Direct URLs, in this order:
   - Demo:
     ```bash
     export DATABASE_URL="PASTE_DEMO_DIRECT_URL_HERE"
     export DATA_ENCRYPTION_KEY="PASTE_DEMO_KEY_HERE"
     python -m flask db upgrade && python -m flask bootstrap && python -m flask db current
     ```
   - Trials (all at once):
     ```bash
     export DATABASE_URL="PASTE_TRIALS_DIRECT_URL_HERE"
     export DATA_ENCRYPTION_KEY="PASTE_TRIALS_KEY_HERE"
     python -m flask trial migrate-all
     ```
   - Each paying customer: same commands as the demo, with their URL and key.
   **Check it worked:** the last command, `flask db current`, prints the database's version, e.g.
   `a7c41e0d9b21 (head)`. **`(head)` at the end means "fully up to date with the code".** If you see
   a code without `(head)`, or nothing at all, the update didn't finish: run `python -m flask db upgrade`
   again and read the error it prints. (The code changes with every database update, so don't
   compare it with this example; only look for `(head)`.) For trials, `migrate-all` does this check
   itself and ends with `All trial schemas are up to date.`

   `bootstrap` only fills empty reference tables and encrypts any leftover plain values; it never
   changes your data. Then `unset DATABASE_URL DATA_ENCRYPTION_KEY`, merge to `main` and push.

**Quote to cash (invoices, reminders, online approval, revisions, costs)** adds six new tables in one
database update (`a9d3e7f1c5b2`) and is *safe to update after deploy*: until **Update all** runs, those
cards and pages stay hidden and everything else works as before. Notes for support:
- Invoices are numbered `PREFIX/2026-27/001` per financial year (April–March); a cancelled invoice keeps its
  number. A quotation with invoices can't be deleted. GST is CGST+SGST when the place of supply is the
  business's state (from its GSTIN), IGST otherwise; no GSTIN on the business means plain invoices without GST.
- Once invoiced, the balance due uses the invoice total (which may include GST).
- Approval links (`/q/<token>`) work without a login, even when the business's plan is read-only.
- Costs & profit are admin-only and never printed or shown to customers.

**Pushes that don't need a build.** Every Vercel project built from this repo (demo, trials, console and
each customer) skips the build when a push only changes `docs/`, `tools/`, `tests/`, `static/ads/`,
`ad-videos/` or `.md` files (`tools/vercel_ignore_build.sh`, set as `ignoreCommand` in `vercel.json`).
Those deployments show as **Canceled** ("Ignored Build Step") in Vercel: that's expected, and the live
site stays on the last real deploy. A **Redeploy** of the same commit (e.g. after changing an
environment variable) always builds.

---

## 8. Support requests

### "Change my company name / GSTIN / logo"
The WhatsApp message includes the company and app address (e.g. `acme.quote-room.co.in`), which
tells you whose database to use. Check it's genuine, then (their direct URL):
```bash
python -m flask company-status
python -m flask company-unlock gstin      # or: name, logo, --all
```
They change it once in **Admin → Settings**; it locks again when they save.

For a **trial**, use the trials direct URL and add `--trial NAME`:
```bash
python -m flask company-status --trial acme
python -m flask company-unlock gstin --trial acme
```

### "I forgot the admin password"
Another admin can reset it in **Admin → Users**. If there's no other admin (their direct URL):
```bash
python -m flask shell
```
```python
from werkzeug.security import generate_password_hash
from app import db
from app.models import User
u = User.query.filter_by(username='admin').first()
u.password_hash = generate_password_hash('NEW_PASSWORD_HERE', method='pbkdf2:sha256')
db.session.commit()
```

### Razorpay payments not being recorded
In their app, **Admin → Payment Settings** should show all three ticks. Usually the webhook secret in
Razorpay doesn't match the one saved in the app, or the webhook URL / event (`payment_link.paid`) is wrong.

---

### Other companies (a customer that quotes under more than one name)

Off for everyone. To allow it: console → Customers → the customer → Features → **Other companies** → choose how many
(1–10) → Save. Their admins then get **Admin → Other companies**: each company's name, logo, phone, email, address,
GSTIN, tagline and (optionally) its own UPI / bank details. On a quotation they pick **From: …** under the customer's
name; that quotation's PDF, link, WhatsApp, email and invoice use that company (the app itself keeps the main company).

- Paying customers only: the switch is on the Customers page, and the app ignores it on a trial or the demo.
- The same section lists their companies (GSTIN, logo, how many quotations use each, what's locked).
- Name, GSTIN and logo lock once saved, like the main company; tick one under that company → **Unlock for one change**
  when they ask you to correct it. A company used by a quotation can't be deleted.
- Setting it back to 0 hides the menu and the picker; quotations already from another company keep it.
- Invoices from every company share one numbering series. Online payment links use the main company's Razorpay.
- No database update needed.

## 9. Ending a customer

> **With the console:** for an export, open the customer → **Show connection details** (gives the two values
> for step 1). After the deletion date: customer page → **Delete** (removes their app, database and login;
> type `delete NAME` to confirm). Then remove them from your password manager list.
1. Before the deletion date (end + 30 days) they can ask for an export. With their direct URL and
   key (section 2), write readable CSV files (one per table; a raw database dump would be encrypted):
   ```bash
   python -m flask export-data ~/Desktop/acme-export                # trial: add --trial acme
   ```
   Zip and send them securely, then delete the folder.
2. After the deletion date: delete their Vercel project, their Neon project and the GoDaddy CNAME.
3. Remove them from your password manager list.

---

## 10. Troubleshooting

| You see | Cause | Fix |
|---|---|---|
| `pg_config executable not found` during `pip install` | an old database-driver version without a build for your Python | Pull the latest code (`requirements.txt` pins `psycopg2-binary==2.9.13`) and reinstall |
| `ModuleNotFoundError: No module named 'flask_migrate'`, path shows `/opt/homebrew/…` | Homebrew's Flask ran, not the project's | Activate the venv, reinstall requirements, use `python -m flask …` |
| `Error: No such command 'trial'` | same as above, or not in the project folder | `cd ~/Documents/Harshith/QuotationTemplate && source venv/bin/activate` |
| `password authentication failed for user 'neondb_owner'` | wrong/placeholder password in `DATABASE_URL`, or the password was reset | Copy the string again from Neon → Connect; check with the `grep -c "PASTE_"` command |
| `DATABASE_URL` seems unchanged after `export` | missing double quotes (the `&` in the URL) | Wrap the URL in `"…"` |
| Command prints `<TENANT_BASE_DOMAIN>` | that variable isn't set on your Mac | Harmless; it means `quote-room.co.in`. Optional: `export TENANT_BASE_DOMAIN=quote-room.co.in` |
| Vercel domain: *Invalid Configuration* | DNS record missing or wrong | Click "Show DNS configuration", match GoDaddy exactly, Refresh |
| Vercel domain: *Generating SSL Certificate* | normal after DNS is valid | Wait a few minutes |
| Browser: "can't find server" right after adding a domain | your computer cached the old answer | Wait 10–15 minutes or try a private window / phone on mobile data |
| Trials project's `vercel.app` address shows "Not found" | expected: only trial addresses are served | Nothing to fix |
| Vercel log: `Missing required environment variable(s): DATA_ENCRYPTION_KEY` | key not added to that Vercel project | Add it (section 3e), redeploy |
| `DATA_ENCRYPTION_KEY is not a valid key` | typo, or a `SECRET_KEY` pasted instead | Copy the key again from your password manager |
| `This data was encrypted with a different key` | the key you exported belongs to another project | Export the key that matches the `DATABASE_URL` |
| `This data is encrypted but DATA_ENCRYPTION_KEY is not set` | key not exported on your Mac | `export DATA_ENCRYPTION_KEY="…"` for that project |
| `This is the shared trials database … --trial NAME` | a single-business command (company-status, plan, bootstrap, …) run on the trials database | Add `--trial NAME` (see `python -m flask trial list`); for trial dates use `trial extend` |
| `This is the shared trials database: don't run "flask db upgrade" on it` | `db upgrade` pointed at the trials database | Use `python -m flask trial migrate-all` instead |
| Site errors right after a push with a new migration | code deployed before the migration ran | Run the migrations (section 7) now; the site recovers on the next request |

---

## 11. Costs and limits (Vercel limits page, Sept 2026, so recheck occasionally)

| | Hobby (free) | Pro |
|---|---|---|
| Commercial use | **not allowed** | allowed |
| Projects connected to one Git repo | 25 | 150 |
| Domains per project (e.g. trials) | 50 | unlimited |
| Deployments per day (a push redeploys every project) | 100 | 6,000 |

- Plan: upgrade to **Pro on the first customer payment**. One seat covers all projects.
- **Neon** free plan limits the number of projects; upgrade before you run out.
- Past ~100 paying customers, consider moving paying customers into the shared multi-schema app
  as well (one project, one deploy, one migration run).

---

## 12. Environment variable reference
`.env.example` in the repo root lists every variable with comments.

## Telegram alerts (new trials, booked calls, payments)

An instant Telegram message for each new trial, booked call and payment, with the phone (tap to call), WhatsApp and
"Open in console" buttons (app/notify.py). Also a "📝 Trial request" when someone fills in the website's form: set the same three on the **website** project
too. A request with no "🆕 New trial" after it means they stopped before creating their app (console dashboard →
"Requested, app not set up yet"). Set up in console → Features → Telegram alerts:
1. Telegram → @BotFather → /newbot → copy the token.
2. Vercel, on the **console** and the **trials app**: `TELEGRAM_BOT_TOKEN` (and `CONSOLE_URL` on both, e.g.
   https://ops.quote-room.co.in, for the console button). Redeploy.
3. Open the bot, tap Start; console → Features → **Find my chat ID** → add `TELEGRAM_CHAT_ID` on both. Redeploy.
4. **Send a test.** QA: a separate bot (or the same chat) on the QA projects, so test alerts are easy to tell apart.

**Reminders:** 30 to 45 minutes before each demo or call on the Schedule (`/reminders/tick`, every 15 minutes from 6:40 am to
10:25 pm India time; vercel.json, needs Vercel Pro and `CRON_SECRET` on the console). One each; moved to another time, it comes
again for the new time. Call-backs have a day but no time, so they're on Today and in the morning message instead.

## AI calls (console → AI calls)

An AI assistant (Sarvam Voice Agents) phones each new website request within a minute or two and agrees a demo at one of the
free times in Features → Call bookings (app/ai_calls.py). Off until switched on. The console page has the steps in order; the
owner alone sees it. What the agent says is kept in Sarvam; docs/ai_calls_agent.txt is a copy, with its variables and settings.
- **Variables, console only:** `SARVAM_API_KEY`. The agent's IDs, version and phone number are typed on the page. The website
  uses `SIGNUP_URL` and `SIGNUP_SECRET`, which it already has; without them it can't ask for a call. `CRON_SECRET` on the
  console (already there for the daily job) is needed for the morning calls and second tries.
- **While it's on,** the website's form doesn't ask when to call (the AI agrees the time on the phone; the question comes back
  when it's off) and says an AI assistant may call. The privacy policy always says so, as one person can be called by hand.
- **One call at a time:** the next goes out when it ends. **One call per request,** inside the hours set. The queue is ours: `/ai-calls/tick` runs every half hour from 8:30 am to
  9 pm (vercel.json; needs Vercel Pro) for night requests and second tries. No answer: two more tries. Noting the request
  yourself (Requests → Save) stops a call that is still waiting. Switching off by hand cancels every waiting call.
- **One person, by hand:** the 🤖 AI call button on a request (Sales calls, Requests, Today; the owner only), once calling is set
  up, switch on or off. The same hours and second tries; it can call someone again, but not after "don't call me" or with a demo
  booked. These calls don't count towards the limit.
- **Free times** go to the agent with the call. The time agreed is booked when the call ends, if it's still free; if not, you're
  told to call them.
- **Results:** on the request (Requests, by "AI call") and on Telegram. "Not interested" closes the request; it's under
  Requests → Not interested. Anything unclear, and any call Sarvam never reported on within 15 minutes, is yours to call.
- **It switches itself off** after the number of requests set, so the first run can be judged.
- **Changed the agent?** Commit it in Sarvam and type the new version number on the page.
- **Trying it on QA first:** on `qa-console` add `SARVAM_API_KEY` and a new `SIGNUP_SECRET` (not the live one), and set
  `CONSOLE_URL=https://ops.qa.quote-room.co.in` (never the live address: Sarvam reports the result there). Redeploy, fill in
  the page and press **Call me**. For the whole way from the form, `qa-www` also needs `SIGNUP_URL=https://ops.qa.quote-room.co.in`
  and the same `SIGNUP_SECRET`, and `qa-console` the QA website's `LEADS_DATABASE_URL` and key. The calls are real and paid.
  Second tries and morning calls don't go out by the clock on QA (no `CRON_SECRET` there).
- **Before real calls:** Sarvam's written answer that the number may be used this way (TRAI rules on automatic calls).
