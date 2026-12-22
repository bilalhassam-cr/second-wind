# Advanced setup

For a first review or a normal update, start with [getting started](getting-started.md).
Use `init` to add a named account from either host. Use [assistant setup](assistants.md)
for Muse and Grok Bot. The optional wizard here is for Claude Code's hooks,
usage panel, model picker and task-boundary handover.

The examples assume a default Claude Code installation. Adjust `SW` if you
installed the skill elsewhere.

```sh
SW="$HOME/.claude/skills/second-wind"
python3 "$SW/scripts/second_wind.py" start
python3 "$SW/scripts/setup.py" --detect
```

## Before using the wizard

1. Review the existing configuration, active roles and sign-ins. Use
   `upgrade-config --dry-run` for version 2 or 3. Keep a working version 4.
   The older Codex Wind product has a separate `migrate-codex-wind` command.
2. Choose the accounts. Each client spends its own allowance. Availability,
   reset periods and available models can differ even on one login.
3. Confirm which profile should hold the conversation. Connect each worker
   using its official client. Select the intended browser profile and workspace
   on the consent page. The account owner completes the login.
4. Choose the level and whether to enable the panel and scheduled refresh.
   Explain the effects before making changes. Review is the safest starting point.
   Work mode can make changes unattended.
5. Check whether an existing named account already uses a proposed role name,
   such as `codex`. Keep the named account or choose a different role. The
   wizard refuses conflicting destinations before writing hooks.

## Service levels

| Level | Default mode | Behaviour in Claude Code |
| --- | --- | --- |
| `reviewer` | Review | Session brief and terminal routing hook |
| `worker` | Work | Also watches for a limit and a model change |
| `relief` | Work | Also announces a handover at a task boundary when a threshold is reached |

The thresholds default to 90% of the five-hour window and 80% of the week.
`--five-hour 85 --seven-day 75` changes them. Review the permission table
in [the skill](../SKILL.md) before choosing work. A Codex work profile normally
uses workspace-write. Explicit `--codex-full-access on` removes the sandbox
for all selected Codex work roles. Omit it to preserve an existing setting for
the same profile. Do not transfer this permission to another identity.

## Creating a second Claude profile

```sh
mkdir -p "$HOME/.claude-secondary"
CLAUDE_CONFIG_DIR="$HOME/.claude-secondary" claude auth login --claudeai
CLAUDE_CONFIG_DIR="$HOME/.claude-secondary" claude auth status --json
```

Check the returned email and sign-in method in private. A browser may use its
current account even when an email hint was supplied. If needed, start the
login with `BROWSER=/usr/bin/true` and open the printed consent URL in the
right browser profile. Keep the URL private. Wait for the flow to complete.

For the default directory, **leave `CLAUDE_CONFIG_DIR` unset**. On macOS,
setting it explicitly to `~/.claude` can select a different Keychain entry.
Do not symlink profiles together or move credentials between them. Keep
`ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` out of subscription setup.

### The optional reader profile

`--reader ~/.claude-usage` selects a third Claude profile, signed into the
**same account as the primary**. Use a separate directory and the same steps
as above. It can isolate background usage reads from the desktop app's
credential. The reader does not delegate work.

## Codex

Use a ChatGPT sign-in in the Codex CLI. Check it with `codex login status`.
For a single default account `init codex` is sufficient. A desktop workspace
switch can change the sign-in under `~/.codex`. If you want a stable independent
destination, give it a separate `CODEX_HOME`.

```sh
mkdir -p "$HOME/.codex-work"
CODEX_HOME="$HOME/.codex-work" codex login
CODEX_HOME="$HOME/.codex-work" codex login status
```

Sign into each home separately. Where the account and administrator allow
device authorisation, `codex login --device-auth` is another option. Complete
the flow yourself. Do not change authentication policy to enable it.
A fresh home has its own settings. Check any project-specific requirements
in `AGENTS.md`. There is no need to copy an existing `auth.json`.

A named account uses `add codex --name work --profile-dir "$HOME/.codex-work"`.
The optional wizard has three Codex roles, `codex`, `codex2` and `codex3`.
Give each a distinct directory. For example, add these arguments to the
full wizard command below if you want two Codex roles.

```text
--codex on --codex-dir ~/.codex-work --codex-label "Work"
--codex2 on --codex2-dir ~/.codex-personal --codex2-label "Personal"
```

Run `status ACCOUNT`, `usage ACCOUNT --refresh` and `models ACCOUNT --refresh`
after setup. Second Wind uses the [Codex app server](https://learn.chatgpt.com/docs/app-server)
over local standard input and output for account details, plan-level windows
and models. `LIMIT` reports an exhausted window even when the identity
matches. It never reads authentication files to infer an identity.
An older client can fall back to login status, an interactive usage panel
for wizard roles or a saved catalogue. Treat an unverified email as unverified.
A role's plan and identity can change separately. The runner compares known
wizard plan labels during live sign-in checks. Check the workspace if the
email matches but the plan differs. Named accounts can require an explicit
plan with `init codex --name work --plan "Plus"`. Review both before repinning.

## Grok CLI

Use the `grok` command. Sign in through its own client, then check `grok models`.
Keep `XAI_API_KEY` out of the environment when using a subscription. A developer
API key selects separate billing. `init grok` connects the current sign-in.
The [Grok Bot app](assistants.md#grok-bot) is a different destination.

## Cursor Agent

Use `cursor-agent` explicitly. The generic `agent` name can refer to another
client. Check `cursor-agent status` after interactive sign-in. Use `init cursor`
for this account. A deliberately configured `auth: "api_key"` profile uses
`CURSOR_API_KEY` for delegation and cannot read the interactive usage panel.
The panel reports Included, Auto and API pools where available. On-demand
credit does not establish headroom in those pools.

## Antigravity CLI

Second Wind looks for `agy` on PATH and then
`/Applications/Gemini.app/Contents/Helpers/agy` on macOS. An explicit `--binary`
overrides discovery. Open the command interactively and follow the vendor's
login flow. The Gemini desktop session may be separate. Check `agy models`,
then use `init antigravity` for a default profile.

For another Google sign-in, give the CLI its own private home. Run these
commands after choosing an unused directory. Substitute the full executable
path if needed.

```sh
other="$HOME/.second-wind/antigravity/work"
mkdir -p -m 700 "$other"
HOME="$other" SSH_CONNECTION='127.0.0.1 0 127.0.0.1 0' agy
python3 "$SW/scripts/second_wind.py" add antigravity --name google-work --home "$other"
python3 "$SW/scripts/second_wind.py" usage google-work --refresh
```

For a dedicated home, Second Wind passes the same environment to select
the CLI's per-home credential storage on macOS. Keep the folder private.
Newer clients provide `agy login --status` and [`agy usage --json`](https://antigravity.google/docs/cli/commands/usage/).
Older versions can use `agy models` and the headless `/usage` command.
If the client does not disclose an email, status shows `AUTH`.

The reader keeps quota pools separate. Some plans only report weekly limits.
Review runs in plan mode with a terminal sandbox, uses file-reading tools and
disables slash commands when supported. Work skips permission prompts.
Use the exact model and variant available under the selected home.

## Write the Claude integration

This example enables one secondary Claude profile, a Codex worker and the
usage panel, with scheduled refresh disabled. It needs `jq` and both profiles
signed in. Remove the secondary argument if you do not use one.

```sh
python3 "$SW/scripts/setup.py" --write --level reviewer \
  --primary "$HOME/.claude" --secondary "$HOME/.claude-secondary" \
  --codex on --codex-dir "$HOME/.codex-work" --codex-label "Work" \
  --codex2 off --codex3 off --grok off --cursor off --no-launchd
```

`--write` configures the **whole integration**. Supply all intended roles
and the desired refresh policy on each run. It preserves additional named
accounts, aliases, model preferences, custom logging options and supported
tuning. It backs up changed settings. It can edit Claude settings, add hooks,
set up a private runtime mirror and trust the empty reader workdir.
`--force` permits incomplete sign-ins and is rarely appropriate.

Restart Claude Code. A running session can otherwise write its older trust
list back over the new one. Verify the result.

```sh
python3 "$SW/scripts/setup.py" --check
python3 "$SW/scripts/setup.py" --accounts
python3 "$SW/scripts/second_wind.py" health
```

For a deliberate identity or plan change, refresh the reading, verify it and
use `setup.py --repin ROLE` for the specific role. For a lost login use
`login NAME --print` followed by `login NAME` in the shared command.
Do not run a full rewrite to repair a single account.

## Scheduled refresh and optional controls

* On macOS the wizard normally installs `com.second-wind.refresh`. Use
  `--no-launchd` to skip it. The default interval is 15 minutes, adjusted
  with `--refresh-minutes`. It runs the private mirror at
  `~/.second-wind/runtime/usage-refresh.sh --if-claude-running`, avoiding
  reads under Documents. It skips idle and dark-wake sessions. The mirror
  is refreshed on installation if one exists.
* `--usage-panel on|off` is also available by itself. It manages only the
  plugin's own entry in `CLAUDE_CODE_PLUGIN_DIRS` for the primary profile.
* `--model-picker on` adds routes with usage figures alongside Claude Code’s
  own model list and update notices. A refresh leaves a custom `modelPicker`
  or symlinked settings file alone. Remove Second Wind’s own rows with
  `python3 "$SW/scripts/model-picker.py" --off`. See [routing](routing.md).
* `--field-notes on` opts into local diagnostics. Avoid private details in
  manual notes. Review all reports before sharing.
* A live Claude model probe spends allowance. Ordinary setup and refresh
  leave this off. See [model choices](getting-started.md#choose-a-model).

[Configuration](config.md) · [Troubleshooting](troubleshooting.md) ·
[Claude Code behaviour](claude-code.md) · [Assistant connections](assistants.md)
