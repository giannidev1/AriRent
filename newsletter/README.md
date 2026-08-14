# The Justrite Daily — automated bi-weekly newsletter

A self-updating website that reads the free, machine-readable feeds from the
verified source stack, ranks every item against the six newsletter sections,
stars the revenue-critical signals, and republishes itself **every 1st and
15th** via GitHub Actions → GitHub Pages. No server, no ongoing cost, no
manual step once it's switched on.

```
Federal Register API ─┐
OSHA RSS feeds ───────┤
Trade press RSS ──────┼─► build.py ─► score & rank ─► site/index.html ─► GitHub Pages
(15 live sources)     ┘        (sources.yml taxonomy)      + sources.html
```

## What it produces

A single scrolling briefing styled to match the source-stack document:

- **Top signals this edition** — items touching a revenue-critical trigger
  (NFPA 30/855, flammable-liquid rules, Section 232, data-center buildout,
  named competitors) pulled to the top across every source.
- **Six sections** — *What changed in the rules · Who got cited · Where the
  buildings are going · Competitor & channel · Cost & tariff watch · Emerging
  markets.* Each item shows its source, date, matched keywords, and a snippet,
  linking back to the primary source.

## The sources it polls (all free, no login)

| Section | Live feeds |
|---|---|
| Rule changes | Federal Register API (OSHA, EPA, PHMSA, BIS/Section 232) + OSHA Federal Register RSS |
| Who got cited | OSHA news-releases RSS |
| Buildings | Manufacturing Dive, Construction Dive, Data Center Dynamics, Supply Chain Dive |
| Cost & tariff | Federal Register (Section 232) + Mining.com + keyword filter |
| Emerging markets | Energy-Storage.news, BioPharma Dive, USNI News, Mining.com |
| General safety | ISHN |

Paywalled / email-only / account-required sources in the stack (MDM, AIHA,
Compute Atlas, SEMI, IR pages, EPCRA Tier II, state permit portals) can't be
polled anonymously and are tracked manually — they are intentionally **not**
shown on the page.

## Everything lives in `sources.yml`

Adding a feed or retuning where items land needs **no code change** — edit the
config:

- `feeds:` — add an RSS feed (`type: rss`, `url:`) or a Federal Register query
  (`type: federalregister`, `agency:`, optional `term:`). Set `default_section`.
- `sections:` — the six sections and the keywords that route items into them.
- `highlights:` — phrases that promote an item to *Top signals* and star it.

## Run it locally

```bash
pip install -r newsletter/requirements.txt
python newsletter/build.py          # writes site/index.html + newsletter/data/latest.json
open site/index.html
```

`build.py` never crashes on a dead feed — it skips it, logs it, and keeps going;
it only fails the build if *every* source is unreachable (so it never publishes
an empty edition).

## Turn on automatic publishing (one-time, ~2 minutes)

1. Push this branch and merge to `main`.
2. In the repo: **Settings → Pages → Build and deployment → Source = GitHub
   Actions**.
3. That's it. The workflow (`.github/workflows/newsletter.yml`) runs on the 1st
   and 15th at 13:00 UTC, and you can trigger it any time from the **Actions**
   tab → *Build & publish The Justrite Daily* → **Run workflow**. The live URL
   appears in the deploy step (`https://<owner>.github.io/<repo>/`).

## Want an editorial paragraph each edition?

The pipeline is deterministic (fast, reliable, free). If you also want a
human-style "what changed / what it means for demand" paragraph written on top
of the ranked data, that's a natural add-on: a bi-weekly Claude routine can read
`latest.json` and prepend a written summary. Ask and I'll wire it in.

## Files

```
newsletter/
├── sources.yml              # feeds + section/highlight taxonomy (edit this)
├── build.py                 # fetch → score → rank → render pipeline
├── requirements.txt
├── templates/index.html.j2  # the page design
├── data/latest.json         # last generated edition (committed for reproducibility)
└── source-stack.html        # your original verified source guide (served as sources.html)
.github/workflows/newsletter.yml   # bi-weekly cron + Pages deploy
```
