# Run a Marktplaats snipe inside Claude (no server, no extra app)

This runs a snipe entirely on Claude: a scheduled Claude Code task checks Marktplaats every hour, and a Claude artifact page shows what is for sale. You open the page in the Claude app on your phone. Nothing runs on your own computer.

## The parts

- **`scripts/marktplaats_watch.py`**: one check. It searches Marktplaats with the Atlas adapter (standard library only, nothing to install), keeps the time each listing was first seen, and marks the ids that are new since the previous check.
- **`scripts/claude_snipe_page.html`**: the page. It reads every document in the `snipes` collection of its own database and shows each search as cards: price, title (links to the listing), category, seller, first seen. New finds have a red border. A switch hides parts and add-ons under 100 euro.
- **A scheduled Claude Code task**, run in a cloud environment whose network allows `www.marktplaats.nl`. Each run reads `snipes/<name>` from the page's database, runs the script, writes the result back, and finishes with a short message. With push notifications on, a run that finds something new reaches your phone.

## Set it up again (or add another search)

1. Publish `scripts/claude_snipe_page.html` as an artifact and declare the `db` capability for it (owner writes, viewers read).
2. Create a scheduled task in a Claude Code environment that allows `www.marktplaats.nl`, hourly, a fresh session each run, push notifications on, with a prompt that:
   - checks out this branch,
   - reads `snipes/<name>` from the page's database (the built-in `ArtifactData` tool, or `db_get` of the claude-artifacts connector),
   - runs `python3 scripts/marktplaats_watch.py --query "<words>" --max-price <euro> [--location "Utrecht, 25"] --previous prev.json`,
   - writes the JSON it prints back to `snipes/<name>` (with the document's version),
   - lists the new listings in its final message, or says there are none.
3. For a second search, use another document name (for example `snipes/prusa`) in a second task. The page shows every search it finds.

## Limits

- Checks run at most once an hour (the shortest schedule for a scheduled task), and each check is a short Claude session that counts toward your usage.
- The page cannot show photos: artifact pages may not load pictures from other sites. Open a card to see them on Marktplaats.
- If Marktplaats changes its search API, checks report the error on the page instead of new listings.
