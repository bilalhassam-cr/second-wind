# Working on Second Wind

One Python runner serves Codex, Claude Code and the terminal. Start with
[README.md](README.md) for the user experience. [CLAUDE.md](CLAUDE.md) records
client-specific behaviours. [TESTING.md](TESTING.md) describes the release
checks. The instructions shipped to assistants live in
[second-wind/SKILL.md](second-wind/SKILL.md).

## Find the owning code

| Area | Files |
| --- | --- |
| Host discovery, links, copies and launcher | `install.py`, `install.sh`, `wind`, `second-wind/agents/openai.yaml` |
| Shared account and delegation behaviour | `second-wind/scripts/second_wind.py` and `swlib.py` |
| Setup, upgrade and recovery | `onboarding.py`, `setup.py`, `update.py`, `health.py` |
| Codex subscription and model lists | `codex_client.py`, `codex-status.py`, `models.py` |
| Client panels and scheduled readings | `ptyreader.py`, `*-usage.py`, `usage-refresh.sh`, `swlib.RUNTIME_FILES` |
| Claude-only hooks and routing | `hooks/`, `route.py`, `model-picker.py`, `second-wind/usage-panel/` |
| Muse and Grok Bot | `muse.py`, `muse_window.py`, `second_wind.py`, `bot_bridge.py` |

Paths without a prefix are under `second-wind/scripts/`. The old
`codex-wind/` adapter exists for migration. Keep shared behaviour in the
canonical runner and keep the installed skill independent of the checkout.

## Development checks

* Keep the runtime compatible with Python 3.9 and its standard library.
  Use POSIX shell for the launchers. Test both CLI and skill paths.
* A linked install runs this checkout immediately. Use a disposable home
  for tests and avoid changing real sign-ins, model settings, hooks or jobs.
  A test of the reverse bridge can start real work. Use a fake bot.
* Respect named profiles, aliases, model choices and permission settings.
  Preserve data across repeated upgrades. Never extract OAuth credentials,
  share a key between clients or redirect an unverified request.
* Test refusal paths. A changed sign-in, expired reading, missing permission
  or uncertain delivery must not result in an automatic retry to a different
  account. An assistant receipt can be pending even with an exit code of zero.
* Keep account data, task content, local paths and secrets out of tracked
  files and test output. Use synthetic examples and `user@example.com`.
  Use British English and avoid em dashes in repository prose.

Run `python3 -m unittest discover -s second-wind/tests` and the relevant
standalone tests. For reader changes, also test the private runtime mirror.
For changes to command names or installation, check the README, shipped
skill references and `site/index.html` together.
