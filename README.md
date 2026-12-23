# Second Wind 2.0

**Ask a second account to review your work, or give it a task of its own.**

Start in Codex, Claude Code or a terminal. Choose a named account, a workspace
and a permission level. Second Wind checks the sign-in, runs the client and
keeps a private record of the result. You decide when to hand work over.

[First review](#your-first-review) · [Upgrade](#already-using-second-wind) · [Account setup](second-wind/references/getting-started.md) · [Muse and Grok Bot](second-wind/references/assistants.md) · [Changes](CHANGELOG.md)

For a walkthrough, open [the interactive setup guide](site/index.html) in a browser
from your local checkout. On macOS use `open site/index.html`. It works offline.

## Your first review

You need Python 3.9 or newer, Git, and one supported client signed in to the
account you want to use. Start with Codex below, or replace `codex` with
`claude`, `grok`, `cursor` or `antigravity`. The installer flag selects **where
the skill appears**. The account you add selects **who receives a task**.

```sh
git clone https://github.com/bilalhassam-cr/second-wind.git
cd second-wind
./install.sh --codex
./wind
./wind init codex
./wind status codex
./wind run codex --review --dry-run
```

These steps send no model prompt. `init` verifies an existing sign-in and
records a profile. It leaves hooks, folder trust and background jobs alone.
A new configuration defaults to review.

To review a real project, change into **its** directory. The following command
sends the prompt and uses that account's allowance.

```sh
printf '%s\n' 'Review the current diff. List the two highest-risk bugs with file names, line numbers and a test for each.' |
  ~/.second-wind/bin/second-wind run codex --review --prompt-file -
```

You can also use `--prompt-file /path/to/task.txt` and `--workspace /path/to/project`.
`./wind` runs from the checkout. The installed command works from any directory
without changing your shell or `PATH`.

### Use it in your editor

| Install into | Command | After restarting |
| --- | --- | --- |
| Codex | `./install.sh --codex` | Select Second Wind in the app or use `$second-wind` in the CLI |
| Claude Code | `./install.sh --claude` | Type `/second-wind` |
| Both | `./install.sh --both` | Use the same accounts, settings and history in either |

Try “Use Second Wind to show my accounts” or “Ask my work Codex account for
an independent review of the current diff. Leave the files alone.”

Fresh Codex installs use `~/.agents/skills/second-wind`. An existing
`~/.codex/skills` installation stays in place. An explicit `CODEX_HOME` selects
its own skills directory. Claude Code normally uses `~/.claude/skills`.
`./install.sh` offers a choice in an interactive terminal. Use `--dry-run` to
preview it, `--link` to follow the checkout, or `--copy` to replace a link
with a copy. See [custom locations and profiles](second-wind/references/getting-started.md).
If a second sign-in receives tasks but its own menu lacks the skill,
[share the installed skill with that profile](second-wind/references/getting-started.md#start-from-a-second-sign-in).

## Already using Second Wind?

From your clean, tracked checkout, use your original install target. This
example updates both hosts.

```sh
git pull --ff-only
./install.sh --both --dry-run
./install.sh --both
./wind start
./wind health --quick
```

Restart the hosts. Installation preserves existing links, account configuration,
permissions and history. It keeps the previous installed copy under
`~/.second-wind/backups` and updates an existing usage-reader mirror.
**Check the default mode** in `start`. An existing work default still permits edits.

If the old updater already pulled 2.0 into a linked checkout, run the installer
once for your existing hosts. This adds the launcher and repairs reader files.
`./wind update --check` detects a missing launcher or incomplete reader folder.

* **Version 4 configuration** already works. Use `./wind status` to check
  sign-ins and `./wind models --refresh` to check account-specific catalogues.
* **Version 2 or 3 configuration** can be previewed with
  `./wind upgrade-config --dry-run`. Then use `./wind upgrade-config`. It saves
  a private backup next to `config.json` and leaves sign-ins and hooks alone.
* **Codex Wind** users can run `./wind migrate-codex-wind` once. It imports
  accounts, aliases and exchanges, checks for identity conflicts and keeps
  the originals.
* **Grok Bot background worker** users should inspect `./wind bridge status`
  and the saved conversation before restarting a previously authorised service.
  See [bridge recovery](second-wind/references/bot-bridge.md).

Future updates use `./wind update --check` to inspect and `./wind update` to
review and install. The updater requires a clean checkout and fast-forwards
from its upstream. See [upgrade and recovery](second-wind/references/getting-started.md#upgrade-and-recovery).

## Everyday commands

| Command | What it does |
| --- | --- |
| `./wind` or `./wind start` | Offline overview of accounts, cached usage, pending replies and next steps |
| `./wind status [ACCOUNT]` | Check one sign-in or check accounts concurrently without a model prompt |
| `./wind usage [ACCOUNT]` | Show cached usage as **percent used**. Add `--refresh` to read live counters |
| `./wind models ACCOUNT --refresh` | List the models and effort levels available to this account |
| `./wind models ACCOUNT --set MODEL --effort LEVEL` | Save a preference in Second Wind. Use `--reset` to follow the client again |
| `./wind run ACCOUNT --review --dry-run` | Preview the destination, workspace, permissions and model offline |
| `./wind health --quick` | Explain cached faults. Omit `--quick` to check local wiring as well |
| `./wind history 7` | Count replies, failures and incomplete calls, with median reply time by account |
| `./wind --help` | List commands. Add `--help` after a command for its options |

`start`, `status`, `usage`, `models`, `health` and `history` accept `--json`.
A sign-in is `READY` when the expected identity matches. `AUTH` means the client
reports a sign-in but the expected identity is unverified. `LIMIT` means Codex
reported an exhausted plan window. Keep that profile idle until its reset.
Treat `BLOCKED` or `NOT READY` as a stop. `status` exits with 3 if there are
no accounts or any selected account is blocked, unavailable or exhausted.
Check the individual states in JSON. `AUTH` alone can return 0.

Use `--model` and `--effort` on `run` for one task. Model availability and
effort levels vary by account, plan and client version. For a single Claude
account, `./wind models ACCOUNT --refresh` reads the native `/model` menu and
separates labels that require a client update. It sends no model request.
To verify exact IDs, `./wind models ACCOUNT --refresh --probe-claude` sends
real test prompts and **uses allowance**. Probing is off by default. If you
previously enabled `models.probe_claude`, a scheduled or all-account refresh
can also send test prompts. A previous CLI reply and the current interactive
picker can differ. Check the update notices before switching.

## What a worker can do

A review is the right starting point for a second opinion. Use `--work` only
for changes you authorise. Work can proceed without further permission prompts.

| Destination | Review | Work |
| --- | --- | --- |
| Codex | Read-only sandbox, hooks, plugins, apps and resolved MCP servers disabled | Workspace-write with automatic approval review. Unsandboxed only with explicit `full_access: true` |
| Claude Code | Read, Glob and Grep with hooks and MCP disabled | Bypasses permission prompts |
| Grok CLI | Read-tool allow list | Bypasses permission prompts |
| Cursor Agent | Plan mode | Force mode |
| Antigravity CLI (Gemini) | Plan mode and terminal sandbox | Skips permission prompts |
| Muse and Grok Bot | A report-only instruction in the message | The assistant acts with its own permissions |

Plan modes and instructions cannot guarantee read-only behaviour. Use one
writer per checkout, inspect the actual diff and run the relevant tests.
Claude Code also supports an optional [usage panel, picker and announced
task-boundary handover](second-wind/references/claude-code.md). A direct
delegation lasts for one task.

## Muse and Grok Bot

**Muse** uses the Mac app's visible chat and macOS Accessibility.
`./wind muse doctor` checks the existing window without opening a conversation.
It stops on an unexpected screen, a draft or an approval. New profiles use a
new side chat. Choose `--main-chat` for an explicit one-off handoff or
[set a preferred chat](second-wind/references/assistants.md#send-once-and-collect-later).

After setup, `./wind muse test` previews a connection check offline.
To verify a real reply, `./wind muse test --send` uses a new side chat
and a unique ID. This uses Muse allowance. For a late reply, run
`./wind muse check` instead of sending another test.

To find the conversation in your browser, run `./wind muse link`. It prints
the private link after checking the assistant in the Mac app. When a
reply settles, Second Wind can save the verified conversation ID in
your local receipt. That lets you find the chat even if Muse search
misses it. Open the link in the same Muse account. Nothing is sent.
For the last settled conversation, `./wind muse link --saved` reads the
private receipt offline. This skips checking the current app sign-in.
The live lookup can wait up to 150 seconds while Muse loads side chats.
Use `./wind muse doctor` for an immediate window check.
If several side chats have the same title, Second Wind can search Muse
for the short message ID and verify the original request. Finish any
open sidebar search first.

`--detach` returns a receipt when the message appears. `./wind muse check`
collects the reply. A retry notice requires inspection. For a manual
handoff use `./wind muse draft --prompt-file task.txt`.

**Grok Bot** is separate from the Grok CLI. Start with the app's draft link.
`./wind grokbot draft --primary --prompt-file task.txt` prepares a review for
you to inspect and send. The link contains the prompt. Keep it private.
On a Mac, `./wind grokbot doctor --desktop --bot "Assistant"` checks the
visible chat's name, draft and usage notice. Replace Assistant with the exact
bot name. This check leaves the message log alone and needs no API key.
The older conversation API is **experimental** and can return HTTP 404 even
when the key is valid. `./wind grokbot doctor` checks a saved route without
sending a message. Automatic delivery depends on that route.

**For a review from Grok Bot**, a bot with desktop command access can call
Claude or Codex directly and receive the reply on standard output. Existing
bridge users can run `./wind bridge local --check`. First-time users can
[set up a desktop review](second-wind/references/bot-bridge.md#use-a-direct-desktop-review)
with `bridge setup --local-only`. This needs no bot API key or background
worker. The app's permissions and usage limits still apply.

For either assistant, provide the context it needs. **Check a pending or
uncertain delivery before doing anything else. Never resend automatically.**
See [setup, limitations and recovery](second-wind/references/assistants.md).

## Results and privacy

A successful review returns the worker's reply. A detached Muse run can
return as soon as the prompt appears. Check the reply before relying on it.

| Exit | Meaning |
| --- | --- |
| `0` | Command succeeded. A detached receipt can still be pending |
| `1` | A health, usage, model or sign-in check needs attention, or the client failed |
| `2` | Invalid arguments, setup or preflight failure, or a client error. Read the delivery message |
| `3` | At least one status or assistant check is blocked |
| `4` | No usable reply. Check the conversation for a late response |
| `75` | Allowance exhausted according to a current reading or the client. Override a known bad reading only with `--ignore-usage` |
| `124` / `130` | Timeout / interruption. A remote assistant may still be working |

Other client exit codes pass through. `~/.second-wind/config.json` contains
account metadata. Private exchanges under `~/.second-wind/log` include prompts,
replies and diagnostics. The default cap is 200 KiB per exchange and retention
is 30 days. Monthly ledgers remain. `SW_HOME` selects a different state directory.
Review any diagnostics before sharing them.

Use accounts you control and check your provider's terms. There is no shared
subscription endpoint. Second Wind uses the clients' own sign-ins, the Muse app
window, or a separately configured user key for the legacy Grok Bot API.
[Anthropic terms](https://www.anthropic.com/legal/consumer-terms) ·
[OpenAI terms](https://openai.com/policies/terms-of-use)

## Remove the installation

`./install.sh --uninstall --dry-run` previews removal. `./install.sh --uninstall`
asks before removing the skill, launcher, its Claude integration, its refresh
job and the Grok Bot worker with its stored service key. It keeps account
configuration, history, archived installs and vendor sign-ins.

[Configuration](second-wind/references/config.md) ·
[Troubleshooting](second-wind/references/troubleshooting.md) ·
[Verification](TESTING.md) · [MIT licence](LICENSE)
