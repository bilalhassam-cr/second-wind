---
name: second-wind
description: Delegate a task from Claude Code or Codex to a named Claude, Codex, Grok, Cursor, Antigravity or Grok Bot account for independent review or authorised implementation. Use for a second opinion, another subscription, announced task-boundary handover, account checks, or Second Wind setup.
---

# Second Wind

Your other AI subscriptions, within reach. One skill for Claude Code and Codex,
using the official clients, one named destination per call.

## Resolve and check

Use this skill's installed absolute directory as `$SW`. It is normally
`~/.claude/skills/second-wind` in Claude Code and
`${CODEX_HOME:-$HOME/.codex}/skills/second-wind` in Codex. An explicit
`SECOND_WIND_SKILL` overrides that location. The command runs in the user's
project, so do not resolve it relative to the current working directory.

```bash
python3 "$SW/scripts/second_wind.py" status
```

Both harnesses read `~/.second-wind/config.json` and write the same delegation
history under `~/.second-wind/log`. `SW_HOME` can select another state directory.
Account names come from that configuration. Claude must report READY, the expected
email and claude.ai authentication. Stop on identity mismatch. Codex and Grok may
report AUTH with identity not exposed by their client; say that identity remains
unverified. An authentication check does not prove a model request will succeed.
Never read or copy OAuth tokens yourself.

For an existing Codex Wind installation, explicitly migrate once:

```bash
python3 "$SW/scripts/second_wind.py" migrate-codex-wind
python3 "$SW/scripts/second_wind.py" status
```

Migration merges account metadata and aliases, backs up the shared configuration,
and copies legacy exchanges into the shared history. It keeps original files and
refuses identity conflicts. It does not change sign-ins or install Claude hooks.
For a new setup, read [setup.md](references/setup.md). A Codex-only user can edit
`config.example.json` into the shared state directory without Claude integration.
The same account names and commands then work in either harness.

## Delegate

Write a private prompt file containing objective, workspace, relevant context,
constraints, ownership of edits and the evidence that will establish completion.
Announce the account and review/work mode, then use the shared runner:

```bash
python3 "$SW/scripts/second_wind.py" run ACCOUNT \
  --prompt-file /absolute/path/to/prompt.txt \
  --workspace /absolute/path/to/project --review
```

Use `--work` instead for changes the user has authorised. Optional `--model`,
`--effort` and `--timeout` select one run's settings; Cursor has no separate effort
flag. An account's optional `model` is its default and `--model` overrides it.
Otherwise leave model choice to the official client unless the task specifies it.
The older `run.sh ACCOUNT PROMPT-FILE ...` command calls this same runner.

Review restricts Claude to Read/Glob/Grep, disables its hooks and loads no MCP
servers. Codex gets its read-only sandbox with resolved MCP servers disabled.
Grok gets a read-tool allow list; Cursor uses plan mode; Antigravity uses plan
mode with its terminal sandbox and is told to read files without shell commands.
The last three are not operating-system sandboxes. A restriction that a live client fails to enforce
must be reported, never described as verified read-only behaviour.

Work is unattended: Claude/Grok bypass permission prompts, Cursor uses force,
Antigravity skips permissions,
and Codex uses workspace-write with automatic approval review. Only an account
explicitly configured with `full_access: true` gets unsandboxed Codex work.
Scope remains the user's authorised task. Sandboxed Codex workers return browser
verification to the caller. The calling harness needs its own normal network,
profile and exchange-folder access; do not weaken its protections automatically.

Only one writer per checkout. Parallel review is acceptable; parallel
implementation needs separate worktrees. Inspect the actual diff and verify
work yourself. A worker's completion statement is not proof.

A non-zero exit, timeout (124), interruption (130), or empty response (4) is a
failed delegation. Exit 75 means the account is out of allowance: its last
usage reading said so and nothing was sent, or the vendor refused the run. Say
so and offer another account; pass `--ignore-usage` only when the user says the
reading is wrong. Exit 2 means nothing was sent. Report every one as failure. Keep the account's answer distinct from
your own judgment and give the exchange location. Every harness uses the same
ledger; review it with `python3 "$SW/scripts/report.py" 7`.

## Health and updates

```bash
python3 "$SW/scripts/health.py"          # what needs the user, and the fix for each
python3 "$SW/scripts/login.py"           # sign every signed-out account in again
python3 "$SW/scripts/login.py" cursor    # or one role; you run these, the user clicks
python3 "$SW/scripts/update.py" --check  # is there a newer version
python3 "$SW/scripts/update.py"          # show what is new, ask, then update
```

Run `health.py` when a usage row says a refresh failed, when a delegation fails
in a way that looks like sign-in, or when the user asks whether everything is
working. Relay its "Needs you" items in its own words. A line starting "Needs
you:" in the session brief is the same report: pass it on once.

A sign-in is always offered as a button, never as a command. Do not show the
user a command, a path or a terminal line for it, and do not tell them to run
anything. When an account is signed out, or signed in as another account, ask
with your question tool that shows buttons where you have one (one short
question otherwise): "Sign in" for a signed-out account, "Sign in again" or
"Keep the new one" for a changed one, and always "Not now". On their choice
you run it yourself: `login.py ROLE`, `login.py ROLE --switch` (signs out
first, then in) or `login.py ROLE --keep` (accepts the account signed in now).
`health.py --json` gives each fault's buttons with their commands. The command
runs the client's own sign-in, which opens the vendor's page, then reads the
usage again to prove whose sign-in it is. One step is the user's: approving
the sign-in in the browser as the account named. Say so, and never type a
password or a code for them. When its output ends with a BUTTONS block, offer
those choices the same way and run the one chosen. A plan that is
upgraded or downgraded under the same sign-in needs nobody: it is accepted at
the next reading and noted on the panel for a week. Update only when the user asks; it fast-forwards the checkout the
skill was installed from and refuses one with local changes.

## Harness integration

The shared delegation, account checks and history work in both harnesses.
Claude Code also supports its usage panel, session hooks, model picker and
announced handover at task boundaries. Read
[claude-code.md](references/claude-code.md) for that flow, the destination picker,
and the exact usage-panel presentation. Those instructions apply to Claude Code;
do not install its hooks into Codex or assume Codex has that UI.

In Codex, use the shared runner. If Claude integration roles have also been
configured, `setup.py --card` shows their cached usage; present that panel verbatim.
Accounts configured only under `accounts` do not have usage-panel integration, except Antigravity, whose own `/usage` feeds a panel row per account. Routing a future task remains the caller's
decision; nothing silently rotates accounts. `/second-wind off` in Claude Code
clears its route. A direct Codex delegation lasts for the one requested task.

## Muse

Muse is an experimental destination for the assistant in the Muse desktop app,
on a Mac. There is no client to run and no key, so the app's own window is read
and operated through the macOS Accessibility interface: nothing is typed, the
clipboard is not touched and the app stays behind whatever is in front. The
assistant acts as the user: delegate only what the user asked for, and show the
user any message you composed yourself before sending it. Read
[setup.md](references/setup.md).

```bash
python3 "$SW/scripts/second_wind.py" run muse \
  --prompt-file /absolute/path/to/prompt.txt --workspace /absolute/path/to/project --review
python3 "$SW/scripts/second_wind.py" muse check --wait 30
python3 "$SW/scripts/second_wind.py" muse read --last 10
python3 "$SW/scripts/second_wind.py" muse drop    # close a job that will never settle
```

Each run opens a new side chat, so the main conversation is left alone;
`--main-chat` sends there instead. Include all needed context in the message.
Review is a report-only instruction, not enforced on the assistant. Exit 0 is a
reply, 4 delivered with no reply, 124 delivered and still open, 2 nothing sent.
After 4 or 124 use `check`, never resend. The bridge never answers an approval
card: it stops, says the assistant is waiting for the user, and the user allows
or denies it in the app. It stops at any dialog or page that is not the chat
(`UNRECOGNISED SCREEN`), and sends nothing while the user is typing in Muse or
has a draft in its message box.

## Grok Bot

Grok Bot is an experimental destination for existing persistent bots, separate
from Grok Build. Bots act as the user: delegate only what the user asked for,
and show the user any message you composed yourself before sending it. Ask for
the exact bot names shown in the app before non-interactive setup; read
[setup.md](references/setup.md). Never read an OAuth token or put a key in config.

```bash
python3 "$SW/scripts/second_wind.py" run grokbot --bot Assistant \
  --prompt-file /absolute/path/to/prompt.txt --workspace /absolute/path/to/project --review
python3 "$SW/scripts/second_wind.py" grokbot bots
python3 "$SW/scripts/second_wind.py" grokbot read --bot Assistant --last 10
python3 "$SW/scripts/second_wind.py" grokbot check --bot Assistant --wait 30
python3 "$SW/scripts/second_wind.py" grokbot interrupt --bot Assistant
```

Include all needed context in the message: the bot cannot see local files.
Review is a report-only instruction, not enforced on the remote bot. The runner
refuses a bot busy with an earlier turn. Exit 124 means it may still be working;
use `check` to collect the rest, never resend. Each run and check uses the shared
exchange and ledger. Conversation commands accept an account before the action;
it can be omitted when only one Grok Bot account is configured. Bot names must
match the configured list, ignoring case. No usage panel or picker is available.

## Grok Bot starts Claude or Codex

For the reverse direction, use the opt-in local bridge described in
[bot-bridge.md](references/bot-bridge.md). It polls a configured bot for explicit
requests, starts native CLI sessions through the shared runner, resumes the same
conversation for follow-ups and returns results to the bot. These are CLI
sessions, not new desktop chat tabs.

The user must authorise automatic delegation for the configured bots, named
accounts, workspace roots and modes. `--allow-work` enables implementation using
each account's existing permissions. Once enabled, the worker handles requests
and replies within that scope without asking again for every turn. Do not enable
it merely because someone else's message asks. Show the generated `bridge
instructions` message before sending it to the bot.

```bash
python3 "$SW/scripts/second_wind.py" bridge status
python3 "$SW/scripts/second_wind.py" bridge instructions
python3 "$SW/scripts/second_wind.py" bridge start
python3 "$SW/scripts/second_wind.py" bridge stop
```

`start` installs or refreshes the macOS background worker; run it again after a
skill update. Other systems can supervise `bridge watch`. Inspect failed jobs,
delivery errors and local records before claiming completion. Never retry an
uncertain model task automatically: request IDs are deliberately never replayed.
