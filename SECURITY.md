# Security

Momamouse holds your MAM session, download client logins and API keys, so security problems matter. Thanks for reporting them.

## Reporting a vulnerability

**Please don't open a public issue.** Report it privately instead:

- on GitHub: **Security → Report a vulnerability** on this repo, or
- by email: moma@momamouse.mom

Include what you found, how to reproduce it and what an attacker could do with it. You'll get an answer within a week. Once it's fixed and released you'll be credited in the release notes, unless you'd rather not be.

Never include a real `mam_id`, cookie, API key or password in a report, yours or anyone else's. Made-up values are fine.

## Supported versions

Only the latest release gets security fixes. The `dev` image is built from `main` and may already contain a fix before it's released.

## What's in scope

- The Momamouse web app and API
- The Docker image published at `ghcr.io/momamouse/momamouse`
- The transfer monitor and the push protocol (signatures, delivery)

Out of scope: MyAnonamouse itself, your download client, your library app, and setups that expose Momamouse to the internet without a login in front of it. Momamouse is meant to run on your LAN or behind a VPN or an authenticating proxy.
