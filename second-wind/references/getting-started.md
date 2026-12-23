# Get started with Second Wind 2.0

A **host** is where you ask for help, such as the Codex app or Claude Code.
An **account** is where a particular task runs. Either host can ask any
configured account. Only one client needs to be installed for your first task.

## Set up one account

From the repository, run `./install.sh --codex`, `./install.sh --claude` or
`./install.sh --both`. A copy is the default for a new installation. The
installer prints the exact launcher path. The commands below use a shell
variable so they work from your project.

```sh
SW="$HOME/.second-wind/bin/second-wind"
"$SW" start
```

If you use a separate `SW_HOME`, use its `bin/second-wind` launcher. You can
also run `./wind` directly from the checkout. `start` works offline before
you have an account. It checks installed commands and local state only.

Use the vendor's own client to sign in first. Pick the matching line below.
You can also preview an addition with `--dry-run`.

| Signed-in client | Connect the default profile | Profile used |
| --- | --- | --- |
| Codex with ChatGPT | `"$SW" init codex` | `~/.codex` |
| Claude Code with a Claude subscription | `"$SW" init claude` | `~/.claude` |
| Antigravity CLI | `"$SW" init antigravity` | `agy` on PATH or the Gemini app on macOS |
| Grok CLI | `"$SW" init grok` | Current interactive sign-in |
| Cursor Agent | `"$SW" init cursor` | `cursor-agent` interactive sign-in |

The name defaults to the client. `add` is a synonym for `init`. Choose a
short name with `--name` and a readable `--label`. Supply `--email` to require a
specific identity before saving. Codex and Claude must disclose an email at
first connection. When the client returns an email, Second Wind saves it as
a pin and requires it on later runs. For clients that only confirm a sign-in,
`AUTH` means the identity is still unverified. `LIMIT` means the Codex
sign-in succeeded but a live plan window has no allowance left. Check the
reported reset before sending work. A missing counter is unknown.

```sh
"$SW" status codex
"$SW" models codex --refresh
"$SW" usage codex --refresh
"$SW" run codex --review --dry-run
```

A dry run never reads the prompt or starts a client. Check the **workspace**
in the preview. From your project, a first review might be as small as this.

```sh
printf '%s\n' 'Read README.md. Which step would confuse a first-time user? Give one concrete fix.' |
  "$SW" run codex --review --prompt-file -
```

That final call sends a prompt. Switch to `--work` only for a task you want
the worker to edit. It can proceed unattended. Verify the diff and test results.
Use `"$SW" history 7` to see how recent calls ended. Each row counts calls,
including later checks. A pending receipt and its later reply are separate
events. `start` shows what still needs collection.

## Add a separate profile

Sign into each new profile using its own official client. For example, if
you already have a signed-in work profile in `~/.codex-work`, use:

```sh
"$SW" add codex --name work --label "Work Codex" \
  --profile-dir "$HOME/.codex-work" --email work@example.com
"$SW" status work
```

Replace example addresses with the intended sign-in. In Claude Code, use
`--profile-dir` for a non-default profile too. For a second Antigravity
account, pass `--home` with its existing, dedicated home directory. An explicit
`--binary` selects the Antigravity executable. See [Antigravity setup](setup.md#antigravity-cli)
for separate sign-in storage on macOS.

Repeating `init` for the same name and profile leaves the account unchanged.
If an existing account has no email pin, `init codex --name work --email work@example.com`
can add one after a live match. It refuses a different existing pin or a
different profile path. A display label does not create a second sign-in.
Cursor and Grok use their respective current interactive accounts.

If one email has workspaces on different Codex plans, check `status NAME` and
add an optional plan check to a named account. For example, run
`init codex --name work --plan "Business Premium"` only if that is the expected
label for this profile. It verifies the email and plan before saving. A
different or missing plan then blocks delegation. After an intentional change,
repeat the command with the new label. Two workspaces on the same plan and
email still need separate profile directories. The plan alone cannot distinguish
them. Wizard roles use their own [plan checks](setup.md#codex) instead.

Keep multiple unsandboxed writers out of the same checkout. Use independent
worktrees for independent implementations. A separate review needs only
the context necessary to check the work.

## Choose a model

```sh
"$SW" models work --refresh
"$SW" models work
"$SW" models work --set MODEL --effort LEVEL
"$SW" models work --reset
```

Replace `MODEL` and `LEVEL` with a supported pair from the live list. Effort
is optional. Cursor includes variants in the model name, so omit `--effort`.
For a single run use `--model` and, where supported, `--effort` on `run`.
The order is the explicit run option, Second Wind account preference, then
the client's configuration and defaults. `--reset` removes the two Second Wind
preferences without editing vendor settings.

Codex uses the [official app server](https://learn.chatgpt.com/docs/app-server)
over local standard input and output. The account, rate-limit and model
queries create no conversation. A status check reuses the identity connection
for the current allowance. A run does the same when the saved reading is
missing or at least five minutes old. An older CLI may only support its status
panel or a cached catalogue. Check the reported source and age. The free,
personal and business accounts on the same machine may have different lists.

For one signed-in, pinned Claude profile, `models NAME --refresh` reads the
native [model menu](https://code.claude.com/docs/en/model-config) in the
reader folder. It never selects a model or answers a trust prompt. On clients
with **More models**, it opens that row only when the picker explicitly says
Enter expands it. A changed screen or an unfamiliar control can leave a
partial list. Check the remaining choices in Claude Code. Labels that need
a newer client appear separately.
`--json` keeps the visible labels under `menu`. The `models` list and its
`refreshed` flag describe exact IDs previously verified with actual requests.
A previous CLI reply can coexist with a native picker update notice. Failed
refreshes and lists at least seven days old leave the saved IDs available for
inspection as `historical`. They do not supply current defaults or switch advice.

Only opt in to `models NAME --refresh --probe-claude` when you want to spend
Claude allowance on test prompts. The advanced `models.probe_claude` setting
enables probes during fleet and scheduled refreshes. It defaults to false.
The one-account menu read stays separate. No suggestion changes a preference.

## Use the skill from either host

Restart the host and select Second Wind. In the Codex CLI, use `$second-wind`.
In Claude Code, use `/second-wind`. When a host cannot find the skill, check
`./install.sh --dry-run` with the original target and inspect the printed path.

* Codex uses [skill discovery](https://learn.chatgpt.com/docs/build-skills).
  A new default install goes to `~/.agents/skills/second-wind`. An existing
  Codex installation or an explicit `CODEX_HOME` is respected.
* Claude Code normally uses `~/.claude/skills/second-wind`. The optional
  [Claude integration](claude-code.md) needs `jq`. Add its hooks and panel
  only if you want them. Running `init` is enough for ordinary delegation.
* `--claude-dir DIR` and `--codex-dir DIR` take the **parent skills directory**.
  `./install.sh DIR` is the older Claude-only spelling. `--link` follows the
  checkout. Preserve that checkout while the link is active, or use `--copy`.
* A custom `SECOND_WIND_SKILL` points the calling assistant to a specific
  installed skill directory. It does not move the shared state.

### Start from a second sign-in

A working account can receive reviews even if its own command menu lacks
Second Wind. Open the intended profile and look for `/second-wind` in
Claude Code or `$second-wind` in the Codex CLI. If it appears, you are set.

For example, to use a separate Claude Code sign-in on macOS or Linux, set
`profile` to its directory. If it needs signing in, run
`CLAUDE_CONFIG_DIR="$profile" claude auth login` and choose the intended
account in the browser. Check the account before adding it to Second Wind.

```sh
profile="$HOME/.claude-personal"
CLAUDE_CONFIG_DIR="$profile" claude auth status
CLAUDE_CONFIG_DIR="$profile" claude
```

If the skill is missing in that profile, exit the client. Link just the
installed skill into the profile. Replace `source_skill` if you installed
elsewhere. The following example leaves an existing destination alone.

```sh
source_skill="$HOME/.claude/skills/second-wind"
target="$profile/skills/second-wind"
if [ -f "$source_skill/SKILL.md" ] && [ -d "$profile" ] &&
   [ ! -e "$target" ] && [ ! -L "$target" ]; then
  mkdir -p "$profile/skills" && ln -s "$source_skill" "$target"
fi
```

For a separate Codex home, set `profile` to that directory and use the
existing Codex skill path as `source_skill`. Check with
`CODEX_HOME="$profile" codex login status` and restart with
`CODEX_HOME="$profile" codex`. Each sign-in keeps its own credentials.
The links follow updates to the original installation. If you remove that
installation later, remove any extra links you made here.

## Upgrade and recovery

1. Check `git status --short --branch` in the original checkout. Keep your
   local edits safe. On a clean branch tracking the intended upstream, run
   `git pull --ff-only`. Re-run the installer with your original host selection.
   An existing link stays linked. Backups of replaced copies are under
   `~/.second-wind/backups`. Restart each updated host.
2. Run `"$SW" start`. Keep a working version 4 configuration. For version 2 or 3,
   use `"$SW" upgrade-config --dry-run` and review the result. Then run
   `"$SW" upgrade-config`. It keeps aliases, profile paths, hooks, timeouts,
   permissions and existing mode. A repeat on version 4 changes nothing.
3. For the separate former **Codex Wind** product, use
   `"$SW" migrate-codex-wind`. The default source is `~/.codex-wind/config.json`.
   Supply `--config PATH` for another source. Original logs and sign-ins remain
   intact. Resolve a reported identity conflict before trying again.
4. Run `"$SW" health --quick` and `"$SW" status`. The first checks saved
   evidence. The second asks the clients and checks configured desktop or bot
   destinations. To fix a signed-out profile, choose **Sign in** in the host
   and approve the intended account in your browser. In a terminal,
   `"$SW" login NAME --print` previews the steps. Omitting `--print` starts
   that selected sign-in. You never need to copy tokens into Second Wind.
5. Check `"$SW" models --refresh` and `"$SW" usage --refresh`. A failed reader
   keeps its last usable reading and reports the failure. Time-expired
   readings are hidden. A zero balance is different from an unknown balance.
6. If you already enabled the reverse Grok Bot bridge, inspect its delivery
   queue before applying the [worker upgrade procedure](bot-bridge.md).
   Installing the skill does not start or restart that worker. A saved
   policy also supports `"$SW" bridge local --check` for desktop reviews
   when the old chat route is unavailable. Keep any pending work in place.

A failed account edit should leave your existing configuration intact.
Successful configuration changes create private backups. If you need to
recover, close writers and compare the last known good `config.backup-*.json`
beside the file before restoring. Keep its permissions at `0600` and the
state directory private. For future updates, `"$SW" update --check` reports
available commits and stale installed copies. `"$SW" update` asks before
installing. An untracked feature branch must be reconciled in Git first.

[Advanced setup](setup.md) · [Configuration keys](config.md) ·
[Assistant bridges](assistants.md) · [Troubleshooting](troubleshooting.md)
