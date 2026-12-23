# Testing Second Wind 2.0

Start with the offline checks. A passing test suite covers the runner and its
fixtures. Record live client behaviour separately, with the operating system,
host, client versions, install type and whether this was an upgrade.

## Repository checks

From the checkout, with Python 3.9 or newer and ShellCheck installed, run

```sh
python3 -m compileall -q second-wind/scripts codex-wind/scripts install.py
shellcheck -s sh second-wind/scripts/*.sh install.sh wind
python3 -m unittest discover -s second-wind/tests
(
  set -e
  cd second-wind
  for file in tests/test_*.py; do python3 -m unittest "$file"; done
)
git diff --check
```

Run the suite on macOS and Linux. The separate-file run catches missing
imports and state leaked by other tests. Installed clients, model allowance
and private credentials should be unnecessary. The tests use temporary homes,
local Git remotes, fake clients, simulated assistant screens and recorded
terminal frames. Keep identities, private paths, credentials, exchanges and
unredacted terminal dumps out of test data. See the
[CI checks](.github/workflows/checks.yml) for the release gates.

If Claude Code supports plugin tests, also check the usage panel.

```sh
claude plugin validate "$PWD/second-wind/usage-panel"
claude plugin test "$PWD/second-wind/usage-panel"
```

## First install in a disposable home

This exercise prints the temporary directory so you can inspect it afterwards.
It does not need a sign-in. Use a new directory on every run.

```sh
(
  set -eu
  scratch=$(mktemp -d)
  export HOME="$scratch/home with spaces"
  unset CODEX_HOME CLAUDE_CONFIG_DIR SW_HOME
  mkdir -p "$HOME"
  printf 'Test home %s\n' "$HOME"
  ./install.sh --both --dry-run
  test ! -e "$HOME/.second-wind"
  ./install.sh --both
  for host in .agents .claude; do
    cmp second-wind/SKILL.md "$HOME/$host/skills/second-wind/SKILL.md"
  done
  ./wind --version
  "$HOME/.second-wind/bin/second-wind" start --json
  test ! -e "$HOME/.second-wind/config.json"
  ./install.sh --uninstall --dry-run
)
```

Open [the setup guide](site/index.html) locally. Try a fresh install and an
upgrade, each host selection and each client. Check the generated commands
against the CLI help. Verify keyboard navigation, narrow screens, dark mode,
copy failure and access to the instructions with JavaScript off.

## Upgrade exercises

Use disposable checkouts and profiles. Keep a second copy of your test data
for byte comparisons.

* Cover copied, linked and mixed installations, a legacy `~/.codex/skills`
  folder, a custom `CODEX_HOME` and an existing private reader mirror. Confirm
  that links stay links and a replaced copy is backed up. Check that the
  launcher works from another directory.
* Use a local upstream to try `./wind update --check` and `./wind update --yes`.
  Check a dirty checkout, a missing upstream and a diverged branch as well.
  If an older updater has already moved the checkout, check that a missing
  launcher or incomplete mirror can still be repaired.
* Run `./wind upgrade-config --dry-run` on version 2 and 3 fixtures. Apply it
  twice and compare the backup, aliases, models, permissions and named homes.
  The second pass should leave the configuration alone. Check a symlinked
  config and an edit made while identity checks are in progress.
* Import legacy Codex Wind exchanges twice. The second pass should add no
  duplicates. Test conflicting account identities before trying a real import.
* Check that no installation changes folder trust, signs a user in, re-enables
  a stopped hook or schedules a job. Check uninstallation only in a disposable
  home, including preservation of history and account data.

## Live checks without a model prompt

Use your own signed-in clients. These commands can open a client, contact a
provider and write a local cache. Review the output privately.

```sh
./wind start
./wind status
./wind models codex --refresh
./wind usage codex --refresh
./wind run codex --review --dry-run
./wind health --quick
./wind history 7
```

Substitute a configured account name where appropriate. Check these cases.

| Client | Expected evidence |
| --- | --- |
| Codex | The right account and plan, the model list and available effort levels for that home, and live limit windows where exposed. Test wrong-account and spent cases with fixtures. |
| Claude Code | Native `/model` choices and update notices for one account. The user's custom picker survives. No probes unless explicitly requested. |
| Antigravity | Named homes retain independent sign-ins and counters. Compare the installed client's `agy usage --json` with the cached display. |
| Grok CLI and Cursor | Compare `/usage` with parsed values. A trust prompt or changed screen should produce a useful error. |
| Muse | `./wind muse doctor` inspects the open chat. `./wind muse test` previews a check offline. With permission, `./wind muse test --send` verifies a reply in a new side chat. From Main chat, run `./wind muse check` and verify that reading the same answer again produces no duplicate. Check a Main chat send separately if authorised. |
| Grok Bot | `./wind grokbot doctor` checks a saved conversation independently of its owner. On macOS use `./wind grokbot doctor --desktop --bot "Assistant"` with the intended bot name. Check empty, busy and capped composers separately. |
| Direct bridge | Use synthetic CLI clients for `bridge setup --local-only`. Verify `bridge local --check` works with no bot API key and produces no request. Confirm duplicate IDs across transports cannot run twice. Check `bridge status --local` contains no prompt, reply, native ID or workspace. |

Check skill discovery after restarting both hosts. In Codex select the skill
or use `$second-wind` in the CLI. In Claude Code use `/second-wind`. Compare
the same named accounts, pending replies and usage across hosts. Verify that a
targeted chat route cannot spill into other chats.

A dry run does not authenticate a worker. `status` returns 3 for an empty,
blocked or exhausted selection. `AUTH` records an unverified identity and can
still return 0. Check the individual states in JSON.

## Delivery, recovery and live costs

Test interrupted deliveries with fixtures first. In particular cover a
streaming or instant Muse reply, a window change just before Send, an
existing draft, a permission prompt and a pending receipt after a restart.
For Grok Bot, simulate a deleted conversation, missing key, network timeout,
concurrent writers and a worker restart with queued or undelivered results.
Verify that reply recovery never resends the original request.

Both drafts below stay local. Use synthetic text. A link can expose its
contents to other software that handles it.

```sh
printf '%s\n' 'A local test' | ./wind muse draft --prompt-file -
printf '%s\n' 'A local test' | ./wind grokbot draft --primary --prompt-file -
```

Real delegations, `--probe-claude` and a live reverse bridge can use allowance
or trigger actions. Only test these with explicit authorisation. Use an empty
disposable workspace without secrets or external tools. For each worker,
compare the workspace before and after a review. In an authorised work test,
ask for a single exact file and verify its bytes. Check the receipt, exit code,
exchange and ledger separately. A pending receipt is not a completed reply.
For Muse and Grok Bot a review is an instruction to the assistant. It cannot
enforce filesystem isolation.

## Reporting a problem

Include the versions, host, install mode, steps, expected result, actual result
and a minimal redacted example. `python3 second-wind/scripts/report.py 7 --share`
writes `~/second-wind-test-report.md`. Inspect it before sharing, especially
your own notes. Keep `--with-details`, account JSON, private paths, prompts,
replies and keys private.

## Historical evidence

On 20 October 2026 a macOS exercise with two Claude profiles, three Codex
homes, Grok and Cursor checked exact work-file contents and clean review
workspaces. Cursor ask mode wrote a file, which is why the runner uses plan
mode. That release also imported 65 legacy exchanges without duplicating them
on the second pass. The November checks added mirror, retention, spent-quota
and update regressions. Repeat the relevant tests after a client upgrade.
Those earlier results apply only to the versions and environments tested.
