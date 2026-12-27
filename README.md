# Critical Care Paper of the Day

Every morning this makes a podcast episode of the Critical Care Reviews
[Paper of the Day](https://criticalcarereviews.com/latest-evidence/paper-of-the-day):
the title, the journal name, and the whole manuscript text read word for word
(abstract and every section). Authors, figures, tables, captions, references
and journal details are not read. Episodes land in a private podcast feed you subscribe to in
Overcast.

## How it works

1. **10:30 UTC daily** (2:30 AM Pacific), GitHub Actions runs `potd_podcast.py`.
2. It reads the newest DOI on the Paper of the Day page (and catches up on up to
   3 missed days).
3. It looks for a full-text PDF, in this order: a PDF you uploaded to `inbox/`;
   the PubMed Central open-access dataset; Europe PMC; Unpaywall.
4. The narration script is built from the publisher's structured full text
   (PubMed Central) when there is one, otherwise from the PDF. With an optional
   `ANTHROPIC_API_KEY` secret, Claude cleans up the PDF text instead (useful for
   messy PDFs; about $0.30 a paper). Without it, everything is free.
5. Piper (`en_US-ryan-high`), a free neural voice that runs on the GitHub
   machine itself, reads it (about 20 minutes of work per paper). Microsoft
   Edge's free online voice sounds more natural but blocks GitHub's servers
   much of the time; set the repository variable `POTD_TTS` to `auto` to try
   it first and fall back to Piper.
   The MP3 is 48 kbps mono, about 20 MB per hour.
6. The MP3 and `feed.xml` are uploaded. The last 60 episodes are kept.

If no open full text exists, you get a short **[Abstract only]** episode.
Upload the PDF (from your library access) to `inbox/` and a full episode
replaces it within a few minutes; see below.

## One-time setup (free, GitHub only)

1. **Repository:** this code lives in a *public* GitHub repository (GitHub
   Pages is free only for public repositories). Anyone could find the
   repository and its episodes, so don't put anything private in it.
2. **First run:** **Actions > Paper of the Day episode > Run workflow.** It
   takes 15 to 30 minutes and creates a `gh-pages` branch with the audio and
   `feed.xml`.
3. **Turn on Pages:** **Settings > Pages > Build and deployment > Deploy from a
   branch**, branch `gh-pages`, folder `/ (root)`, Save. A minute later the
   feed is at `https://<your username>.github.io/<repository>/feed.xml`.
4. **Subscribe in Overcast:** **+** (top right) > **Add URL** > paste the feed
   URL. In the podcast's settings set 2x; Smart Speed and Voice Boost help with
   synthetic voices.
5. **Optional secrets** (Settings > Secrets and variables > Actions):
   - `POTD_CONTACT_EMAIL`: your email, so Unpaywall can find more open-access
     PDFs (it is sent only to Unpaywall and NCBI, not stored in the repo).
   - `ANTHROPIC_API_KEY`: optional Claude clean-up of PDF text (about $0.30 a
     paper). Create it at https://console.anthropic.com.

GitHub Pages keeps the newest 20 episodes (about 400 MB; Pages sites are
limited to 1 GB). Change it with the repository variable `POTD_KEEP_EPISODES`.

### Private hosting instead (Cloudflare R2, also free)
Set the secrets `POTD_S3_BUCKET`, `POTD_S3_ENDPOINT`, `POTD_S3_ACCESS_KEY_ID`,
`POTD_S3_SECRET_ACCESS_KEY`, `POTD_S3_PREFIX` (a long random word) and
`POTD_PUBLIC_BASE_URL` (the bucket's `https://pub-xxxx.r2.dev` URL), and make
the repository private. Episodes then go to the bucket and Pages is not used.

## Paywalled papers
No abstract-only episodes are made. When a Paper of the Day has no openly
available full text, the run opens a GitHub issue titled "PDF needed: ..."
(GitHub notifies you, by email with default settings) and the paper waits
in `state/episodes.json` under `needs_pdf`. Send the PDF to Claude, or
upload the PDF to the `inbox/` folder of this repository (on github.com:
open `inbox`, **Add file > Upload files**, commit). That starts a run right
away. A PDF named with the DOI suffix (`/` replaced by `_`, e.g.
`j.jcrc.2026.155803.pdf`) goes to that paper; any other name goes to the
most recent paper waiting for a PDF. The issue closes once the episode is made. Used PDFs are deleted from the
folder, but they stay in the repository's history, and with Pages hosting the
repository and its episodes are public. Only upload papers you are free to
share, or switch to private hosting first.

## Papers without an open licence
Only Creative Commons papers go on this public feed. Any other paper is voiced
but held back, and the daily job adds it to a separate private feed when two
repository secrets are set: `PRIVATE_FEED_REPO` (owner/name of the private
feed's repository) and `PRIVATE_FEED_TOKEN` (a fine-grained token with Contents
read and write on that repository only). Without them the papers are listed
under `private` in `state/episodes.json` and are not published anywhere.

## Adding your own papers
`tools/add_papers.sh` makes extra episodes for any papers, from a computer with
push access: `tools/add_papers.sh paper.pdf 10.1177/1751143726149 https://...`.
It reads open-access text where it exists, uses your PDF otherwise, and never
commits the PDF. Your papers are kept separately from the daily ones (newest
40, variable `POTD_KEEP_EXTRAS`), so a backlog never pushes daily episodes out.
**Run workflow** with a DOI does the same for an open-access paper.

## Manual runs and options
- **Run workflow** with a DOI makes an episode for any paper.
- Repository variables (Settings > Variables): `POTD_MODEL`, `POTD_VOICE`, `POTD_TTS`
  (any Edge voice, e.g. `en-GB-RyanNeural`), `POTD_KEEP_EPISODES`.
- Local testing:
  `python potd_podcast.py script --pdf paper.pdf --out script.txt` and
  `python potd_podcast.py tts --text script.txt --out ep.mp3`.

## Caveats
- The Edge voice service is free but unofficial and sometimes throttles; the
  Piper fallback covers that, at somewhat less natural speech.
- Episodes are reachable by anyone who has the feed URL. Keep it private.
