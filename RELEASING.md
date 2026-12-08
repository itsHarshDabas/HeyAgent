# Releasing

Names: `hey-agent` on PyPI, `@itsharshdabas/hey-agent` on npm (npm refused plain `hey-agent` as too close to the unrelated `heyagent`). The command stays `heyagent` (`hey-agent` works too).

## One-time setup

**PyPI (trusted publishing, no token):**
1. Sign in at https://pypi.org, open https://pypi.org/manage/account/publishing/ and add a *pending publisher*:
   PyPI project name `hey-agent`, owner `itsHarshDabas`, repository `HeyAgent`, workflow `publish.yml`, environment `pypi`.
2. In GitHub: Settings → Environments → New environment → `pypi`.

**npm (token as a repo secret):**
1. Sign in at https://www.npmjs.com, then Access Tokens → Generate New Token → Granular, with read and write on packages.
   (The package doesn't exist yet, so allow "all packages" for the first publish, then narrow it to `@itsharshdabas/hey-agent`.)
2. In GitHub: Settings → Secrets and variables → Actions → New repository secret `NPM_TOKEN`.

## Each release

1. Bump `version` in `pyproject.toml`, `src/heyagent/__init__.py` (if set) and `npm/package.json`.
2. Create a GitHub release with a tag like `v0.1.0`. The `publish` workflow builds and uploads to PyPI and npm.
   You can also run it by hand from the Actions tab and pick `pypi`, `npm` or `both`.
