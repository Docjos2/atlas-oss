# Security

## Reporting a problem

**Please do not open a public issue, pull request or Discord message for a security problem.** A public report puts other people's keys and data at risk before a fix exists.

Report it privately:

- Go to **[Report a vulnerability](https://github.com/ethanashi/atlas-oss/security/advisories/new)** (the repository's **Security** tab > **Report a vulnerability**). Only the maintainers can read it.

Please include:

- what an attacker could do, and what they need for it (network access to the app, a crafted listing, a link someone clicks);
- steps to reproduce, or a proof of concept;
- the version (`/api/health` shows it) and how you run Atlas (`Atlas.exe`, from source, Docker).

Do not include real keys, cookies or other people's data. Made-up values are enough.

## What to expect

- We read every report and answer as soon as we can.
- Anything that exposes keys, cookies, proxies or personal data, or lets someone run code, is fixed before other work.
- Credit in the release notes if you want it.

Please give us a fair chance to fix it (30 days is usual) before you publish details.

## What counts

Atlas runs on your own machine and, by design, **has no login**: anyone who can reach its port can use it. That is why it listens on `127.0.0.1` only and why [docs/DEPLOY.md](./docs/DEPLOY.md) insists on something with a login in front of it on a server. "The app has no authentication" is therefore known and not a vulnerability by itself.

These are in scope:

- A web page, listing or marketplace response that makes Atlas run code, read local files, or send your keys, cookies or proxies somewhere.
- Another site reading or changing your Atlas data through your browser (cross-site request forgery, DNS rebinding, cross-site scripting).
- Secrets ending up in logs, in the **Copy for Discord** text, or in files outside the data folder.
- A problem in the release pipeline: a workflow that could leak a secret or publish something it should not.

The hosted Atlas AI service is not in this repository. Report problems with it the same private way.

## Supported versions

Fixes go into the newest release. Please update before reporting.

## Questions that are not security problems

Setup trouble, a marketplace that shows Blocked, or a question about how something works: **[join the Discord for help](https://discord.gg/hNpESD4Pyn)**. Keep security reports out of it and use the private form above.
