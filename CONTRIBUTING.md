# Contributing

Thanks for wanting to help! Bug reports, docs fixes and pull requests are all welcome.

For anything bigger than a small fix, open an issue first so we can agree on the approach before you spend time on it.

## Ground rules

**Be gentle with MAM.** Momamouse runs on people's MAM accounts, and an account that sends too many requests can get flagged. Any change that talks to MAM must:

- cache what it can and reuse existing caches
- never retry automatically in a loop, or poll faster than the existing schedules
- respect MAM's limits (one dynamic seedbox update per hour, and back off on HTTP 429)

**No real MAM data.** Don't put real torrent listings, descriptions, usernames, stats, `mam_id` values, cookies or API keys in issues, pull requests, tests or screenshots. Use made-up data. If you need to show what MAM returns, describe the shape and fill it with fake values.

## Development setup

You need Python 3.12 or newer. Node is only needed if you change styles or the website.

```sh
git clone https://github.com/momamouse/momamouse.git
cd momamouse
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
mkdir -p dev-config
CONFIG_DIR="$PWD/dev-config" python app.py
```

Then open `http://localhost:5000`. `CONFIG_DIR` keeps your databases and settings out of the way of a real install.

### Styles

The app uses Tailwind. The built CSS is committed, so you only need this if you change templates or styles:

```sh
npm install
npm run dev     # rebuilds the CSS & reloads the browser while you work
npm run build   # production build, commit the result
```

### Website & docs

The website at [momamouse.mom](https://momamouse.mom) lives in `site/` (Astro & Starlight). If your change affects how something works, please update the docs in `site/src/content/docs/` in the same pull request.

```sh
cd site
npm install
npm run dev
```

## Tests

```sh
pytest
```

Tests must never reach MAM or any other real service. `tests/conftest.py` makes any real HTTP request fail the test, so mock whatever talks to the network. Please add tests for bug fixes and new behaviour.

## Pull requests

- Keep each pull request to one change.
- Make sure `pytest` passes.
- Describe what changed and why, and how you tested it.
- Update the docs if behaviour or settings change.

## Licence

Momamouse is licensed under the [GNU AGPL v3](LICENSE). By contributing, you agree that your contribution is licensed under the same terms.
