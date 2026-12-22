# Configuration

The default state directory is `~/.second-wind`. Use `SW_HOME` to place it
elsewhere. Keep it private and keep `config.json` at mode `0600`. Both hosts
share this file. Prefer [`init` and `add`](getting-started.md) for new accounts.
Use `upgrade-config --dry-run` for an older role layout. Reinstalling leaves
settings alone.

The bundled `config.example.json` shows named accounts. The repository's
`examples/config.example.json` illustrates the optional Claude Code integration.
Replace all sample sign-ins, names and paths. Remove unused entries. Never
store credentials in these files. `setup.py --show` contains private metadata.

## Accounts and settings

| Key | Meaning |
|---|---|
| `version` | Config schema version. This build writes and expects 4. `--check` fails an older one. |
| `accounts` | Named destinations, each with a `kind` and `label`. Supported clients are `claude`, `codex`, `cursor`, `grok`, `antigravity`, `muse` and `grokbot`. Named profiles have their own usage rows where supported. Claude routing hooks use the wizard roles. |
| `accounts.NAME.config_dir` | Required for Claude and Codex. Use a distinct directory for each sign-in. Leave the default Claude environment variable unset. |
| `accounts.NAME.expected_email` | Required for Claude. `init` saves a verified address whenever available and sets `require_identity`. An identity mismatch blocks delegation. Older profiles without a verified pin can show `AUTH`. |
| `accounts.NAME.expected_plan` | Optional named Codex plan pin. `init codex --name NAME --plan "Plus"` verifies it live. A pending workspace switch, a missing plan or an older client may block use until you check the profile. Email and plan alone cannot distinguish two workspaces of the same type. |
| `accounts.NAME.require_identity` | Require the client to return the pinned email. For a legacy unpinned profile, `init CLIENT --name NAME --email ADDRESS` adds a pin after a live match. |
| `accounts.NAME.model`, `effort` | Optional account preferences. `models NAME --set MODEL --effort LEVEL` records them. `--reset` removes both. Run options override these values for one call. Use a complete Cursor variant ID without an effort option. |
| `accounts.NAME.home`, `binary` | Optional Antigravity profile home and executable path. The CLI uses one sign-in per home. See [Antigravity setup](setup.md#antigravity-cli). |
| `models.probe_claude` | Defaults to false. Setting it to true permits real, allowance-consuming Claude prompts during model refreshes, including scheduled ones. |
| `aliases` | Old account name to canonical account name, such as `{"old-personal":"secondary"}`. Aliases share the destination's sign-in and ledger role; they are not separate profiles. Do not reuse existing role names. |
| `level` | `reviewer`, `worker` or `relief`. Sets `defaults.mode`, `failover.enabled` and which hooks setup installs. |
| `primary.config_dir` | The profile that orchestrates and holds the conversation. Usually `~/.claude`. |
| `primary.label` | What the session brief calls this account. Defaults to the role name. |
| `primary.plan` | Plan reported during discovery. The refreshed cache stays authoritative for usage. |
| `secondary.config_dir` | The second Claude profile. Its own account, its own allowance. |
| `secondary.enabled` | Set false to leave it out entirely. |
| `reader.enabled` | Optional third Claude profile used only to read the primary's usage, so a background reader never shares a credential with the desktop app. When false, the primary reader runs with `CLAUDE_CONFIG_DIR` unset. |
| `codex.enabled` | Whether Codex is available as a worker. |
| `codex.config_dir` | The `CODEX_HOME` this role runs under. Default `~/.codex`, which is also the directory the Codex desktop app writes: switching workspace in the app rewrites its `auth.json`, and a role sharing that directory changes sign-in with it. Give the role a directory of its own to stop that. Only a non-default directory is ever exported. |
| `codex.full_access` | When true, work mode runs Codex with `--dangerously-bypass-approvals-and-sandbox`: no sandbox, no approval prompts, and a browser can start, so the browser guard is not added to the prompt. Default false. Review mode is read-only regardless. Set with `--codex-full-access on`, which applies to every Codex role. |
| `codex2.enabled`, `codex3.enabled` | A second and a third Codex sign-in, each in its own `CODEX_HOME`. Same fields as `codex`; the `config_dir` is required and must differ from every other Codex role's. `codex3` is set with `--codex3 on --codex3-dir`, routes as `second-wind/codex3`, and reads into `usage-codex3.json`. Set with `--codex2 on --codex2-dir ~/.codex-personal`, then `CODEX_HOME=~/.codex-personal codex login`. Its reader writes `usage-codex2.json`, its runner name is `codex2`, and its routing ids are `second-wind/codex2` and the alias `codex-personal`. |
| `<role>.account`, `<role>.plan` | Expected wizard identity and plan. A different email blocks delegation. A verified plan change under the same identity can be accepted and announced. Unknown or expired data cannot establish a change. For an intentional switch, verify the live sign-in, refresh usage and run `setup.py --repin ROLE` only for that role. |
| `grok.enabled` | Whether Grok Build is available as a worker. Setup checks the login by running `grok models`, which needs a session and sends no prompt. |
| `cursor.enabled` | Whether Cursor Agent is available as a worker. |
| `cursor.auth` | `interactive` or `api_key`. An API key authorises delegation only: the usage panel needs a session, so `refresh.cursor` stays false. The runner clears every vendor API key it knows about before starting any worker, whichever vendor the key belongs to, and reads this field for the one exception: `CURSOR_API_KEY` is kept for a Cursor worker on an `api_key` sign-in, and cleared otherwise so an interactive session pays. The exchange records what was cleared and what was kept. |
| `thresholds.five_hour_pct` | Handover trigger for the 5-hour window. Default 90. |
| `thresholds.seven_day_pct` | Handover trigger for the weekly window. Default 80. |
| `refresh.interval_minutes` | How old a reading may be before it counts as stale. Default 15. Also the launchd interval. |
| `refresh.workdir` | `~/.second-wind/workdir`, created empty by setup and pre-trusted for each Claude profile and for Codex. The readers start here so a trust modal cannot block them. |
| `refresh.launchd` | Whether the scheduled refresh agent is installed. macOS only. |
| `refresh.model_picker` | Whether the refresh adds route rows with account figures to `/model`. It keeps built-in models visible, marks its own `modelPicker` block and skips existing custom pickers. |
| `refresh.usage_panel` | Whether the usage pop-up mod is listed in the primary profile's `CLAUDE_CODE_PLUGIN_DIRS`. On by default; only our own entry in that list is ever added or removed. |
| `refresh.cursor` | Whether the Cursor usage reader runs. False for an API-key sign-in. |
| `picker.routes` | Optional extra Claude Code routing IDs, e.g. `second-wind/codex/MODEL/LEVEL` with verified values. Use `--picker-routes id,id`. Disconnected workers are omitted. |
| `picker.models` | Per-role preset overrides, e.g. `{"codex":["default"]}`. Leave the role unset to use its discovered catalogue when available. See [routing](routing.md#presets-per-subscription). |
| `failover.enabled` | Master switch for automatic handover. True at level `relief` only. |
| `failover.announce` | Handover always says so. Kept as a key because silence is never the default. |
| `defaults.mode` | `review` or `work` when no mode is passed. Work permissions depend on the client. External assistants default to review. |
| `log.dir` | Where the ledger and the exchange files go. |
| `log.max_exchange_kb` | Size cap per saved exchange. |
| `log.prune_days` | How long exchanges are kept. |
| `timeout_seconds` | Seconds before a delegated call is killed. Setup writes 600; 7200 when the key is absent. |
| `update.check` | `false` stops the once-a-day background check for a newer version. Nothing is ever installed without `update.py` being run. |
| `tested_versions` | Client versions present when setup ran. `--check` warns when an installed client has moved on, because a moved label is the usual cause of a reading that stops parsing. |
| `skill_dir` | Where the skill lives, so SKILL.md can find its own scripts. |

## Service levels for the Claude integration

| Level | Mode | Automatic handover | Hooks installed |
|---|---|---|---|
| `reviewer` | review | off | SessionStart brief, PreModelSwitch routing |
| `worker` | work | off | those two, plus StopFailure, Notification, PostModelSwitch |
| `relief` | work | on | the five above plus the UserPromptSubmit guard |

The guard also goes into the secondary profile, where it exits at once because it is
not the primary session. The status line goes into both.

Two hooks are installed with a matcher so they fire only on the events that mean the
allowance ran out: `StopFailure` on `rate_limit`, and `Notification` on
`quota_auto_resume_fired|quota_auto_resume_stale|quota_auto_resume_disabled`.

## Choosing thresholds

The primary account needs headroom left to orchestrate the handover, which is why the
default trips at 90% rather than 100%. Lower it if you routinely run long sessions and
want the switch earlier; raising it much above 90 risks having too little left to hand
anything over.

The weekly threshold sits lower at 80% on purpose. A weekly window recovers slowly, so
crossing it matters more than a 5-hour window that refills within the day.

## Reading age

Every hook, `--check` and `--accounts` ask the same function:

- **fresh**: younger than `refresh.interval_minutes`.
- **stale**: older than that. Still shown, always with its age.
- **dead**: older than 60 minutes. The guard ignores it and the brief says "no current
  reading" rather than quoting an hour-old percentage.
- **none**: no reading at all.

Antigravity keeps its own quota windows. It hides readings two hours old
or more. A failed refresh is reported separately from any last usable reading.

## Headroom

Claude and Codex: `100 - max(the windows the client reported)`. Both windows are used when
both are printed, so a nearly full weekly window cannot hide behind a quiet 5-hour one, and
a window the panel does not print is skipped rather than fatal. The Codex status panel on
some plans prints the weekly limit and no 5-hour line, and treating that as unreadable made
Codex unroutable. Headroom is unknown only when neither window is present. Grok reports a
weekly window only, so it is `100 - weekly`. Cursor is `100 - max(Included, Auto, API)`.
On-demand availability is context and does not override those pools. Unknown sorts last.

## Files it creates

```
~/.second-wind/
├── config.json                the settings above
├── config.backup-*.json       private snapshots of earlier settings
├── bin/second-wind            installed launcher
├── install.json               installer record
├── backups/                   previous installed copies
├── models-NAME.json           model catalogue for a specific account
├── usage-named-NAME.json      named Claude, Codex, Grok or Cursor reading
├── muse-*.json                local delivery markers
├── grokbot-*.json             local bot cursors
├── bridge/                    optional reverse worker, queue and sessions
├── workdir/                   empty, pre-trusted, where every reader starts
├── runtime/                   the refresh script, swlib, the readers and the
│                              picker, mirrored here because a launchd agent
│                              cannot read a skill kept under ~/Documents
├── usage-primary.json         last primary reading
├── usage-secondary.json       last secondary reading
├── usage-codex.json           last Codex app-server or panel reading
├── usage-grok.json            last Grok weekly reading
├── usage-cursor.json          last Cursor monthly-pools reading
├── usage-antigravity-NAME.json  last reading of each Antigravity account's quota pools
├── refresh-status-*.txt       one outcome line per role: OK, LOGIN EXPIRED,
│                              NO CLI SIGN-IN, TRUST PROMPT, PARSER MISMATCH
│                              or FAILED
├── replaced-statusline.json   any status line we replaced, restored on uninstall
├── no-failover                present = automatic handover off
├── mode                       the one route armed for every session
├── routes/
│   └── <session_id>.json      one route per session: where its next tasks go
└── log/
    ├── YYYY-MM.jsonl          one line per delegated call
    └── <ts>-<pid>-<worker>-<folder>.md   full prompt and reply
```

A status file newer than its reading wins: it describes the attempt that came after
the cached figures.

## The route files

`routes/<session_id>.json` and `mode` are written by `scripts/route.py` and by
the two routing hooks, and read by the prompt guard and the session brief. Never
write either by hand. Both hold the same fields.

| Field | Meaning |
|---|---|
| `worker` | `secondary`, `codex`, `codex2`, `codex3`, `grok` or `cursor`. |
| `model` | Passed to the runner as `--model`. Null means pass none. |
| `effort` | Passed as `--effort`. Null means pass none. |
| `mode` | `review` or `work`, passed as that flag. Absent means `defaults.mode`. |
| `set_at` | Epoch seconds. A route older than 12 hours is ignored and deleted. |
| `label` | What the brief and the guard call the destination. |
| `source` | `chat`, `desktop`, or absent for the model picker. |
| `session_id` | The session the route applies to. `"*"` means every session, and an older file naming no session is read the same way. |

A route applies only in the session that armed it, which is what stops a
destination picked in one chat from telling every other session to send its work
away. One file each is what makes that true: while every route shared `mode`, the
second arming overwrote the first. A session's own file is read before `mode`, so
a route armed here beats one armed for every session, and a bare word in `mode`,
such as `codex` on its own, stays global. `references/routing.md` carries the
rest.

## Files changed by the optional Claude wizard

Setup edits the `settings.json` of the primary and secondary profiles, the `.claude.json`
of each Claude profile it pre-trusts, and the `config.toml` in each Codex role's
`CODEX_HOME` (`~/.codex/config.toml` by default). Before the first edit of
any of them it writes `<file>.second-wind-original`, which is never overwritten, and it
writes a timestamped copy on every later write.

Restart Claude Code after `--write`. A session that was already running holds its own copy
of the project list and can write it back on exit, which drops the trust entry setup just
added. `--check` reads the trust store back for every Claude profile and for Codex and says
`trusted` or `NOT TRUSTED`, so a pre-trust that did not survive is visible rather than
discovered by a reader sitting on a modal.

`--uninstall` removes our hooks, our status line, our `modelPicker` key, the routing
override at `~/.second-wind/mode`, the per-session routes in `~/.second-wind/routes/`,
the runtime mirror and the launchd agent, restores a status line it
replaced, and leaves accounts and logins alone. It leaves
the workdir trust entries in place, because removing them means editing files a running
client may be writing, and it prints where to delete them by hand.

## Muse account

| Key | Meaning |
|---|---|
| `accounts.<name>.kind` | `muse` reads and operates the Muse desktop app's window. macOS only. |
| `assistant` | Optional. The assistant's name as the app shows it beside the message box. When set, nothing is sent unless that name is on the screen. |

```json
{
  "kind": "muse",
  "label": "Muse",
  "assistant": "Juniper"
}
```

Put this entry under `accounts`, for example as `muse`. The account holds no
key and no sign-in of its own: it uses whichever account the Muse app is signed
in to, which is why `assistant` is worth setting. The last job's place in the
conversation lives in a private `muse-*.json` file under `SW_HOME`. These
accounts have no usage-panel or picker integration.

## Grok Bot account

| Key | Meaning |
|---|---|
| `accounts.<name>.kind` | `grokbot` uses the experimental persistent-bot conversation routes. |
| `api_key_env`, `api_key_file` | Exactly one: the environment variable holding the Cursor user API key, or a regular chmod 600 file holding it. The key itself never belongs in config. |
| `expected_email` | Key owner's email, verified by setup and compared before delegation. |
| `bots`, `default_bot` | Exact existing bot names from the app and the default name. Matching ignores case and sends the configured spelling. |

```json
{
  "kind": "grokbot",
  "label": "Grok Bot",
  "api_key_env": "GROK_BOT_API_KEY",
  "expected_email": "user@example.com",
  "bots": ["Assistant", "Research"],
  "default_bot": "Assistant"
}
```

Use the [assistant guide](assistants.md#grok-bot) first. A draft needs no key
or setup. The older transport may return HTTP 404 even with a valid key.
For that transport, put this entry under `accounts` as `grokbot`. Alternatively replace
`api_key_env` with `"api_key_file": "~/.config/second-wind/bot-key"`.
Read cursors live in private `grokbot-*.json` files under `SW_HOME` (normally
`~/.second-wind`). These accounts have no usage-panel or picker integration.
