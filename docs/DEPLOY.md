# Put the connector online: a step-by-step guide

Sign in as **wajahatzyppia4@gmail.com** for every step. It takes about 30 minutes.
If a screen looks different from what's described here, take a screenshot and send it to Claude.

You'll never paste a secret into a chat. Secrets only go into Google's own screens.

---

## Step 0. Merge the code

1. Open the pull request link Claude sent you on GitHub.
2. Scroll down and click the green **Merge pull request** button, then **Confirm merge**.

---

## Step 1. Finish the Google sign-in setup

All of this happens in the Google Cloud project **Zyppia Ads Connector**. Check that its name shows at the top of the page.

### 1a. Consent screen (skip any part you've already done)

1. Open <https://console.cloud.google.com/auth/overview>.
2. **Branding:** set the app name to `Zyppia Ads Connector` and enter your support email.
3. **Audience:** choose **External**, then click **Publish app** so the status says **In production**.
   *(If it stays on "Testing", everyone gets signed out every 7 days.)*
4. **Data access:** click **Add or remove scopes** and tick these:
   - `openid`
   - `.../auth/userinfo.email`
   - `.../auth/adwords` (Google Ads API). If it's not in the list, paste
     `https://www.googleapis.com/auth/adwords` into "Manually add scopes".
   - The three Tag Manager ones (see "Phase 4" below).
   Then click **Update**, then **Save**.

### 1b. OAuth client

1. Open <https://console.cloud.google.com/auth/clients> and click **Create client**.
2. **Application type:** choose **Web application**. **Name:** `Zyppia Ads Connector`.
3. Under **Authorized redirect URIs**, click **Add URI** and paste the address below.
   The number in the middle is your project number. Your Google email showed 1099251542590; if Step 2 prints a different number, use that one.

   ```
   https://zyppia-ads-connector-1099251542590.us-central1.run.app/oauth/google/callback
   ```
4. Click **Create**. A box shows a **Client ID** and a **Client secret**.
   Keep this tab open, because you need both in the next steps.

---

## Step 2. Store the secrets (one copy and paste)

1. Open <https://console.cloud.google.com/> and click the **>_** icon (Activate Cloud Shell) at the top right.
   A black terminal opens at the bottom. If it asks to authorize, click **Authorize**.
2. **Billing must be on first.** If you see a blue "Start your Free Trial with $300" banner, click **Start free** and finish it.
3. Paste this one line and press **Enter**. Wait 1 to 2 minutes until it finishes and you see a line ending in `$` again:

```bash
gcloud services enable run.googleapis.com secretmanager.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
```

4. Then copy this whole block, paste it into the black terminal, and press **Enter**:

```bash
python3 -c "import secrets;print(secrets.token_urlsafe(48),end='')" | gcloud secrets create zyppia-token-key --data-file=-
read -s -p "Paste the OAuth CLIENT SECRET here (it stays hidden), then press Enter: " S; echo
printf '%s' "$S" | gcloud secrets create zyppia-oauth-client-secret --data-file=-; unset S
PN=$(gcloud projects describe "$(gcloud config get-value project)" --format='value(projectNumber)')
for s in zyppia-token-key zyppia-oauth-client-secret; do
  gcloud secrets add-iam-policy-binding $s --member="serviceAccount:${PN}-compute@developer.gserviceaccount.com" --role=roles/secretmanager.secretAccessor >/dev/null
done
echo; echo "DONE. Your connector address will be: https://zyppia-ads-connector-${PN}.us-central1.run.app"
```

5. When it asks, paste the **Client secret** from Step 1b and press **Enter**. You won't see it as you paste, which is normal.
6. At the end it prints **DONE** and your connector address. If that address doesn't match the one in Step 1b,
   go back to the OAuth client and fix the redirect URI.

If it says "project not set", run `gcloud config set project YOUR-PROJECT-ID`
(you'll find the ID on the Cloud console home page), then paste the block again.

---

## Step 3. Create the server (Cloud Run)

1. Open <https://console.cloud.google.com/run> and click **Deploy container** (or **Create service**).
2. Choose **Continuously deploy from a repository** and click **Set up with Cloud Build**.
   - **Repository provider:** GitHub. Click **Authenticate** and sign in to GitHub.
   - If asked, click **Install Google Cloud Build** and give it access to **zyppia-ads-connector** only.
   - Pick the repository `wajahatzyppia4-debug/zyppia-ads-connector`, then **Next**.
   - **Branch:** `^main$`. **Build type:** **Dockerfile**, source location `/Dockerfile`. Click **Save**.
3. **Service name:** `zyppia-ads-connector`  **Region:** `us-central1 (Iowa)`.
4. **Authentication:** choose **Allow public access** (or "Allow unauthenticated invocations").
   This is safe: the connector does its own Google sign-in and lets in only your allowed emails.
5. **Billing:** "Request-based". **Minimum instances:** 0. **Maximum instances:** 2.
6. Open **Containers, Volumes, Networking, Security**, then the **Variables & Secrets** tab.
   Click **Add variable** for each of these:

   | Name | Value |
   | --- | --- |
   | `PUBLIC_URL` | `https://zyppia-ads-connector-1099251542590.us-central1.run.app` (the address from Step 2) |
   | `GOOGLE_OAUTH_CLIENT_ID` | the **Client ID** from Step 1b (ends in `.apps.googleusercontent.com`) |
   | `ALLOWED_EMAILS` | `wajahatzyppia4@gmail.com` (add teammates separated by commas) |
   | `MCC_ID` | `347-642-6639` |

   Then under **Secrets exposed as environment variables**, click **Reference a secret** twice:

   | Name | Secret | Version |
   | --- | --- | --- |
   | `GOOGLE_OAUTH_CLIENT_SECRET` | `zyppia-oauth-client-secret` | latest |
   | `TOKEN_KEY` | `zyppia-token-key` | latest |

7. Click **Create**. Building takes 3 to 6 minutes.
8. When it's done, the page shows a **URL** at the top. Check that it's the same address as in Step 2.
   Open that URL with `/health` added to the end. You should see `{"ok":true}`.

---

## Step 4. Add it to Claude

1. Go to <https://claude.ai>, then **Settings**, then **Connectors**, then **Add custom connector**.
2. **Name:** `Zyppia Google Ads`. **URL:** your address with `/mcp` added to the end, for example:
   `https://zyppia-ads-connector-1099251542590.us-central1.run.app/mcp`
3. Click **Add**, then **Connect**. A Google sign-in opens:
   - Choose **wajahatzyppia4@gmail.com**.
   - If Google says the app isn't verified, click **Advanced**, then **Go to Zyppia Ads Connector**.
     That's expected for a private company tool.
   - Tick the **Google Ads** permission and click **Continue**.
4. In a new Claude chat, open the tools menu and make sure **Zyppia Google Ads** is switched on.

### Try it

- "List my Google Ads accounts."
- "Show campaign performance for DXB - Travel And Tourism for the last 30 days."
- "Which search terms cost the most last week in DXB - Travel And Tourism?"
- "Give me keyword ideas for 'Dubai desert safari' in the UAE." (This works once Basic access is approved.)

---

## Later: adding teammates

Add their Google emails to `ALLOWED_EMAILS` in Cloud Run: **Edit & deploy new revision**, then **Variables & Secrets**.
Each person then adds the connector in their own Claude account and signs in with their own Google login.
They see only the Google Ads accounts that their login can access.

To let someone **only view reports** (no changes), also add their email to a variable named
`READ_ONLY_EMAILS` (commas between emails).

## Later: a spending limit per client

Add a variable named `SPEND_LIMITS`, for example `399-355-6480=100,123-456-7890=50`.
Claude then refuses any change that would make that account's running campaigns' daily budgets add up to more than
that amount (in the account's own currency).

## Phase 4: turn on Google Tag Manager

Do this once, after merging the Phase 4 pull request. Sign in as **wajahatzyppia4@gmail.com**.

1. **Turn on the Tag Manager API.** Open <https://console.cloud.google.com/apis/library/tagmanager.googleapis.com>,
   check the project at the top says **Zyppia Ads Connector**, and click **Enable**.
2. **Add the Tag Manager permissions.** Open <https://console.cloud.google.com/auth/scopes>, click
   **Add or remove scopes**, and paste these three lines into **Manually add scopes**, then click
   **Add to table**, **Update**, and **Save**:

   ```
   https://www.googleapis.com/auth/tagmanager.edit.containers
   https://www.googleapis.com/auth/tagmanager.edit.containerversions
   https://www.googleapis.com/auth/tagmanager.publish
   ```
3. **Wait for the update.** Cloud Run rebuilds by itself after the merge (3 to 6 minutes).
4. **Sign in again in Claude.** Go to **Settings**, then **Connectors**, then **Zyppia Google Ads**. Click
   **Disconnect**, then **Connect**. On the Google screen, tick **every** box (Google Ads and the Tag Manager ones)
   and click **Continue**.
5. **Give your login access to each client's container.** In Tag Manager (<https://tagmanager.google.com>), each
   container needs your Google login under **Admin**, then **User Management**, with **Publish** permission.
   (If the client owns the container, ask them to add **wajahatzyppia4@gmail.com** with Publish.)

### Try it

- "List my Tag Manager containers."
- "Show the conversion actions in DXB - Travel And Tourism and tell me what's wrong."
- "Set up a 'Contact form' conversion for DXB - Travel And Tourism in GTM-XXXXXX that counts when the page URL
  contains /thank-you."

Nothing goes live on a website until you agree to publish.

## Phase 5: turn on Google Analytics, Search Console and Merchant Center

Do this once, after merging the Phase 5 pull request. Sign in as **wajahatzyppia4@gmail.com**.

1. **Turn on the new Google APIs.** Open Cloud Shell (<https://shell.cloud.google.com>), click the three-dot menu,
   **Upload**, and choose `update.sh` (it's in the project files, and in this repository under `scripts/`). Then type
   `bash update.sh` and press **Enter**. It turns on every API the connector needs, rebuilds the server, and prints
   **DONE** when it works (about 5 minutes).

   Or turn them on by hand: open each link, check the project at the top says **Zyppia Ads Connector**, click **Enable**:
   - <https://console.cloud.google.com/apis/library/analyticsadmin.googleapis.com>
   - <https://console.cloud.google.com/apis/library/analyticsdata.googleapis.com>
   - <https://console.cloud.google.com/apis/library/searchconsole.googleapis.com>
   - <https://console.cloud.google.com/apis/library/merchantapi.googleapis.com>
2. **Add the new permissions.** Open <https://console.cloud.google.com/auth/scopes>, click **Add or remove scopes**,
   paste these four lines into **Manually add scopes**, then click **Add to table**, **Update**, and **Save**:

   ```
   https://www.googleapis.com/auth/analytics.edit
   https://www.googleapis.com/auth/analytics.readonly
   https://www.googleapis.com/auth/webmasters.readonly
   https://www.googleapis.com/auth/content
   ```
3. **Sign in again in Claude.** **Settings**, **Connectors**, **Zyppia Google Ads**: **Disconnect**, then **Connect**.
   On the Google screen tick **every** box and click **Continue**.
4. **Access to client accounts.** Your Google login needs to be a user on each client's GA4 property (Editor, to set
   things up), Search Console site (any level), and Merchant Center account (Admin or Standard).
5. **Merchant Center only, the first time:** if Claude says the project isn't registered, say "register the project
   with Merchant Center account 123" and confirm.

### Try it

- "List my Google Analytics properties and tell me what's missing in DXB Travel."
- "Check the tags on https://client.com and tell me if anything is doubled."
- "Write the Tag Manager code for GTM-XXXXXX for a WordPress developer."
- "What are people searching on Google to find client.com? Which searches should we bid on?"
- "Which products in Merchant Center account 123 are disapproved, and why?"

## Phase 6: turn on Google Business Profile and the free rank tracker

Do this once, after merging the Phase 6 pull request. Sign in as **wajahatzyppia4@gmail.com**.
Nothing here costs money: the Business Profile APIs are free, and the rank tracker only uses Google's free
"IDs only" searches plus a small part of a free monthly allowance.

### 6a. Ask Google for Business Profile API access (free, one time)

Google keeps these APIs at zero use until it approves the project. Approval usually takes a few days to two weeks.

1. Open <https://support.google.com/business/contact/api_default>.
2. Choose **Application for Basic API Access**.
3. Fill it in: your email **wajahatzyppia4@gmail.com**, company **Zyppia**, website, and the project number
   **1099251542590** (Cloud console home page shows it). Say what it's for, for example:
   *"Agency tool to manage our clients' Business Profiles: reply to reviews, publish posts, update hours and read
   performance insights, for profiles where we are Manager."*
4. Google checks that your Google login manages at least one verified profile that's been live for a while and has
   a website. Submit, then wait for Google's email.

You can do 6b to 6d while you wait. Until approval, the Business Profile tools say the quota is 0, and the rank
tracker already works.

### 6b. Turn on the APIs and add the permission

1. In Cloud Shell, run `bash update.sh` (upload the new copy from `scripts/` first). It turns on Places API (New) and
   the Business Profile APIs. A note that a Business Profile API "isn't available yet" is normal before approval:
   run `bash update.sh --apis-only` again after Google's email.
2. Open <https://console.cloud.google.com/auth/scopes>, click **Add or remove scopes**, paste this line into
   **Manually add scopes**, then click **Add to table**, **Update**, and **Save**:

   ```
   https://www.googleapis.com/auth/business.manage
   ```

### 6c. Create the rank tracker's API key (one copy and paste)

Paste this whole block into Cloud Shell and press **Enter**. It creates a key that can only call Places API (New),
stores it as a secret, and gives it to the server:

```bash
gcloud services enable places.googleapis.com apikeys.googleapis.com
gcloud services api-keys create --display-name="Zyppia rank tracker" --api-target=service=places.googleapis.com
KN=$(gcloud services api-keys list --filter="displayName='Zyppia rank tracker'" --format='value(name)' --limit=1)
gcloud services api-keys get-key-string "$KN" --format='value(keyString)' | tr -d '\n' | gcloud secrets create zyppia-places-api-key --data-file=-
PN=$(gcloud projects describe "$(gcloud config get-value project)" --format='value(projectNumber)')
gcloud secrets add-iam-policy-binding zyppia-places-api-key --member="serviceAccount:${PN}-compute@developer.gserviceaccount.com" --role=roles/secretmanager.secretAccessor >/dev/null
gcloud run services update zyppia-ads-connector --region us-central1 --update-secrets=PLACES_API_KEY=zyppia-places-api-key:latest
echo DONE
```

### 6d. A safety net so the bill stays at zero

1. Open <https://console.cloud.google.com/billing/budgets>, click **Create budget**, pick this project, set the amount
   to **1** (your currency) and keep the email alerts on. You'll get an email if anything ever costs money.
2. Grid searches are free without limit. Competitor names (up to 15 per scan) and `rank_find_business` come out of
   Google's 5,000 free calls a month, which is roughly 300+ scans a month.

### 6e. Create the separate Zyppia GMB connector

The Business Profile and rank tracker tools live in their own connector, **Zyppia GMB**, so Zyppia Google Ads stays
exactly as it is. It's a second server running the same code with its own address and sign-in.

1. In Cloud Shell, download and run the script (it only reads the Google Ads server's settings, never changes it):

   ```bash
   curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/gmb.sh && bash gmb.sh
   ```

2. At the end it prints a **redirect URI**. Open <https://console.cloud.google.com/auth/clients>, click your OAuth
   client, under **Authorized redirect URIs** click **Add URI**, paste it, and click **Save**. Keep the existing
   Google Ads URI there.
3. In Claude: **Settings**, **Connectors**, **Add custom connector**. **Name:** `Zyppia GMB`. **URL:** the address
   ending in `/mcp` that the script printed. Click **Add**, then **Connect**, and tick the **Business Profile**
   permission. Your login must be an **Owner or Manager** of each client's profile
   (business.google.com > the profile > **Business Profile settings** > **People and access**).

To update the GMB server later, run `bash update.sh` (it updates both servers) or `bash gmb.sh` again.
`bash gmb.sh --rollback` takes only the GMB server back a version.

### Try it

- "List my Business Profiles."
- "Audit the Business Profile of Marina Plumbing and tell me what to fix first."
- "Show unanswered reviews for Marina Plumbing and draft replies."
- "Write a post for this week's offer with a Book button."
- "How did Marina Plumbing's profile do last month? Which searches found it?"
- "Run a 7x7 rank grid for 'plumber' and 'emergency plumber' around Marina Plumbing, 1 km apart, and show it as a heatmap."
- "Find 'Al Noor Dental Clinic Deira' on Maps and run a 5x5 grid for 'dentist' (for a prospect pitch)."

## Phase 7: the separate Zyppia SEO connector

**Zyppia SEO** is a third connector for Search Console, Google Analytics 4 and on-page SEO audits, ending in a ranked
SEO to-do list. It never changes Search Console or GA4, and it changes a website only for WordPress sites you connect
in Phase 8, always as preview, apply, undo. Like Zyppia GMB, it is its own
server running the same code (`CONNECTOR=seo`), so Zyppia Google Ads and Zyppia GMB stay exactly as they are.

### 7a. Create the server

In Cloud Shell, download and run the script (it only reads the Google Ads server's settings, never changes it):

```bash
curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/seo.sh && bash seo.sh
```

It turns on the Search Console, Analytics and PageSpeed APIs (safe if they're already on), makes the SEO server's
own sign-in key and starts the server.

### 7b. Finish the sign-in and add it to Claude

1. The script prints a **redirect URI**. Open <https://console.cloud.google.com/auth/clients>, click your OAuth
   client, under **Authorized redirect URIs** click **Add URI**, paste it, and click **Save**. Keep the existing
   Google Ads and GMB URIs there.
2. In Claude: **Settings**, **Connectors**, **Add custom connector**. **Name:** `Zyppia SEO`. **URL:** the address
   ending in `/mcp` that the script printed. Click **Add**, then **Connect**, and tick **Search Console** and
   **Google Analytics**. Your login needs access to each client's Search Console property and GA4 property.

### 7c. Optional: a PageSpeed key for Core Web Vitals

`cwv_report` works without a key on Google's shared quota, which can run out at busy times. A free key of your own
avoids that:

```bash
gcloud services api-keys create --display-name="Zyppia PageSpeed" --api-target=service=pagespeedonline.googleapis.com \
  --format='value(response.keyString)' | tr -d '\n' | gcloud secrets create zyppia-pagespeed-api-key --data-file=-
bash seo.sh
```

To update the SEO server later, run `bash update.sh` (it updates every server) or `bash seo.sh` again.
`bash seo.sh --rollback` takes only the SEO server back a version.

### Try it

- "List my SEO sites."
- "Make an SEO action plan for dxbtravel.com with its GA4 property."
- "Which searches are gaining impressions on dxbtravel.com this month vs last month?"
- "Find striking-distance keywords for the desert safari pages."
- "Are any of our pages competing with each other for the same search?"
- "Check indexing for the top 50 pages and the sitemap."
- "Crawl https://dxbtravel.com/ (100 pages) and list technical SEO issues."
- "Audit https://dxbtravel.com/desert-safari/ for 'desert safari dubai'."
- "How much traffic do we get from ChatGPT and Perplexity, and which pages do they send people to?"
- "Check Core Web Vitals for the home page on mobile."

## Phase 8: let Zyppia SEO fix WordPress sites

With this, Claude can change a WordPress page's SEO title, meta description, focus keyword, canonical, noindex and
schema, edit its text, add internal links, and create new posts as **drafts**. Every change is a preview first; only
after you say yes does Claude apply it, and each applied change can be undone for 7 days (page text is backed up on
the site before every edit). Content gaps, briefs, internal link suggestions and the AI readiness audit work on any
site without this step.

**One time:** in Cloud Shell, update the code, then run the latest `seo.sh`, which lets the SEO server save
connected sites itself:

```bash
cd ~ && curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/update.sh && bash update.sh
curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/seo.sh && bash seo.sh
```

Then, for each WordPress site (no shell, no passwords to copy):

### 8a. Install the Zyppia SEO Helper plugin

1. Download <https://github.com/wajahatzyppia4-debug/zyppia-ads-connector/raw/main/wordpress/zyppia-seo-helper.zip>.
2. In the site's WordPress admin: **Plugins**, **Add New Plugin**, **Upload Plugin**, choose the zip, **Install Now**,
   **Activate**. If an older version is installed, WordPress asks to **Replace current with uploaded**: say yes.

It works with Yoast SEO, Rank Math, or no SEO plugin (then it prints the title, description and schema itself). It
does nothing for visitors except print schema Claude set. Pages built with Elementor, Divi or Beaver Builder: SEO
fields, schema and drafts work as usual; text edits and links come with a warning, because those builders keep the
visible text outside the normal content, so change that text in the builder instead.

Category and tag pages (including WooCommerce product categories such as /bags/tote/) need plugin 1.2.0 or later:
Claude can change their SEO title, meta description and schema, and edit the category description (or a theme's
extra text field, such as text below the products). To update the plugin, upload the new zip the same way and choose
**Replace current with uploaded**; the site stays connected.

### 8b. Connect it with one click

1. In Claude (Zyppia SEO), ask: "Connect zwore.pk". Claude gives you a link.
2. Open it while logged in to that WordPress site as an **Editor** or **Administrator**. It opens **Tools, Zyppia
   SEO** and shows the site and the connector's address.
3. Click **Approve**. The plugin makes an Application Password called "Zyppia SEO" for your user and sends it only to
   the connector. Changes are made as that user, so a separate Editor user (e.g. "Zyppia SEO") keeps revisions tidy.

To disconnect, revoke the "Zyppia SEO" Application Password under **Users, Profile**. If Approve says Application
Passwords are turned off, a security plugin disabled them (Wordfence: **Login Security**, **Settings**; Solid
Security: **Features**, **Login Security**) or the site isn't on https.

`scripts/wp-site.sh` still adds a site from the shell if you ever need it.

### Try it

- "List my WordPress sites."
- "Rewrite the SEO title and meta description of https://dxbtravel.com/desert-safari/ for 'desert safari dubai' and
  show me the preview."
- "Which pages should link to the desert safari page? Add the best 3 links."
- "Add FAQ schema to the desert safari page from its FAQ section."
- "What content is dxbtravel.com missing? Write a brief for the top gap and create it as a draft."
- "How ready is dxbtravel.com for ChatGPT and AI Overviews?"
- "Undo that last change."

## Phase 9: backlink opportunities (free)

Zyppia SEO finds link opportunities the way an outreach person does, from free data: it searches the web for
resource pages, "write for us" pages, local and niche directories and "best ..." lists on your topics, pages that
mention the brand without linking, and dead links on other sites you could replace. It opens each page to check it,
finds contact details, and drafts the email. A person always sends it; nothing is sent, posted or bought.

The web searches use the **Brave Search API**, which gives $5 of free credit every month (about 1,000 searches;
each tool call uses up to 12).

### 9a. Make a Brave Search API key (one time)

1. Open <https://api-dashboard.search.brave.com>, sign up, and pick the **Search** plan. Brave asks for a card to
   confirm who you are; the monthly credit covers normal use, and searches stop (rather than charge) when it runs
   out unless you add credit yourself.
2. Under **API Keys**, click **Add API key** and copy it.
3. In Cloud Shell, run this and paste the key when asked (nothing shows while you paste):

```bash
read -rsp "Brave API key: " K; echo; printf '%s' "$K" | gcloud secrets create zyppia-brave-api-key --data-file=-; unset K
cd ~ && curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/seo.sh && bash seo.sh
```

Without a key, `free_link_sources` (profiles, review sites, journalist requests), `outreach_draft` and `link_check`
still work, and `broken_link_opportunities` works on page addresses you give it.

### Try it

- "Find free backlink opportunities for zwore.pk: leather shoes and men's shoes in Pakistan."
- "Who mentions Zwore without linking to us?"
- "Check these resource pages for broken links we could replace: ..."
- "Where can zwore.pk get free listings and citations in Pakistan?"
- "Draft an outreach email for the best 3 prospects."
- "Did these pages link to us yet? ..."

## Phase 10: AI answers, Google updates and forecast

`algo_updates` and `seo_forecast` need nothing new: they read Search Console and Google's public Search Status
Dashboard. `ai_visibility_check` asks AI engines that search the web, so it needs at least one key. Gemini is the one
to start with: it answers with Google Search, like AI Overviews and AI Mode.

### 10a. Gemini API key (start here)

1. Open <https://aistudio.google.com/apikey> signed in with your Google account, click **Create API key**, and
   choose the Zyppia Ads Connector project.
2. In Cloud Shell, run this and paste the key when asked:

```bash
read -rsp "Gemini API key: " K; echo; printf '%s' "$K" | gcloud secrets create zyppia-gemini-api-key --data-file=-; unset K
cd ~ && curl -fsSLO https://raw.githubusercontent.com/wajahatzyppia4-debug/zyppia-ads-connector/main/scripts/seo.sh && bash seo.sh
```

Google gives a free monthly allowance of answers grounded in Google Search, then charges per 1,000 (about $14 at the
time of writing; check <https://ai.google.dev/gemini-api/docs/pricing>). One check of 6 prompts uses 6. If Google says
grounding needs billing, turn billing on for the project in AI Studio; the free allowance still applies.

### 10b. ChatGPT and Perplexity (optional, paid)

Same steps with `zyppia-openai-api-key` (from <https://platform.openai.com/api-keys>) or
`zyppia-perplexity-api-key` (from Perplexity's API settings), then `bash seo.sh`. Each check costs a few cents.
The models can be changed with the `OPENAI_MODEL`, `PERPLEXITY_MODEL` and `GEMINI_MODEL` settings.

The Brave key from Phase 9 also adds `web_search`: whether the site is in the top 20 of the web index that Claude
and other AI tools search.

### Try it

- "Is zwore.pk cited in AI answers for its top searches? Who is cited instead?"
- "Which Google updates hit zwore.pk, and which pages lost?"
- "Forecast zwore.pk's organic clicks for the next 12 months."

## Updates

Every time a pull request is merged into `main`, Cloud Run rebuilds and updates the Google Ads server automatically.
The separate GMB and SEO servers update when you run `bash update.sh` (or `bash gmb.sh` / `bash seo.sh`).

To update by hand (or after a failed automatic update), run `bash update.sh` in Cloud Shell. If an update ever
breaks the connector, `bash update.sh --rollback` goes back to the version before.
