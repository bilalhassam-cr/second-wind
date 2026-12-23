# When it goes wrong

## Find the failing step

Run these commands from the checkout, replacing `ACCOUNT` with the account
listed by `start`. The installed `~/.second-wind/bin/second-wind` works too.

```sh
./wind start
./wind health --quick
./wind status ACCOUNT
./wind usage ACCOUNT --refresh
./wind run ACCOUNT --review --dry-run
```

`start` and `health --quick` use local evidence. `status` checks the live
sign-in and configured destination without a model prompt. `usage --refresh`
can replace a stale reading. A preview shows the planned permissions without
starting any client. Check `history 7` for recent outcomes. Use `health` to
check wiring as well. Use `health --tidy` only when you intend to remove
surplus backups.

* **Claude usage throttled**. Check the sign-in with `./wind status ACCOUNT`.
  A usage limit on the reader can leave a working account with old figures.
  When Claude gives a retry time, `./wind usage ACCOUNT` shows it in local time.
  Scheduled and post-task reads wait. A manual `--refresh` can still try earlier.
* **No accounts**. See [first setup](getting-started.md). An older
  configuration may need `upgrade-config --dry-run`. Keep a working version 4.
* **Missing skill or stale copy**. Run `./install.sh --dry-run` with the
  matching host flag. Check the destination, the original checkout and
  `update --check`. Restart the calling application. Uncommitted edits stay
  in place. [Upgrade steps](getting-started.md#upgrade-and-recovery).
* **Wrong account or sign-in expired**. Stop before delegating. Use
  `./wind login ACCOUNT --print` to inspect the intended profile. Use
  `./wind login ACCOUNT` to initiate sign-in after choosing the correct
  browser profile. Confirm the account and plan before accepting a change.
  `AUTH` alone cannot verify a specific person.
* **Missing model or effort**. Use `./wind models ACCOUNT --refresh` and
  check the exact ID, level and catalogue age. For Claude this skips probes
  unless explicitly enabled. See [model choices](getting-started.md#choose-a-model).
* **No reply**. For [Muse](#muse) or [Grok Bot](#grok-bot), read the delivery
  message and the conversation before considering another task. A receipt
  proves only delivery. An interruption can leave work running.

The following sections also cover the optional Claude integration. Set
`SW="$HOME/.claude/skills/second-wind"` or the directory of the installed
skill. `python3 "$SW/scripts/setup.py" --check` inspects the hooks and
reports the conditions blocking handover. `--accounts` shows cached figures.
`report.py 7 --share` creates a local diagnostic file. Review it before sharing,
especially any field notes you wrote.

## A reading says TRUST PROMPT

The client opened a directory-trust dialog and the reader stopped rather than
pressing anything. No reader ever answers a dialog: answering one on your behalf
is a decision it has no business making, and a keystroke sent at a modal it does
not understand can do anything.

`TRUST PROMPT` and `LOGIN EXPIRED` are the only two dialogs a reader names, and
it names them by matching their wording. Any other dialog is not recognised as a
dialog at all: it just sits where the panel should be, and the reading ends as
`FAILED: usage panel did not appear` with the last of the screen attached. So
read the screen tail in the status file before assuming a parser fault.

The cure is the pre-trust setup writes. Check it:

```bash
python3 "$SW/scripts/setup.py" --check | grep -i trust
```

If a profile says `NOT TRUSTED`, restart that client and run `setup.py --write`
again. A Claude session that was already running when setup wrote the entry keeps
its own copy of the project list and can write it back on exit, which silently
drops ours. Opening the client once in `~/.second-wind/workdir` yourself and
accepting the dialog there fixes it too.

The Codex app-server reader does not interact with a panel. An older CLI's
interactive fallback can show a trust modal. Its settings are in the chosen
home's `config.toml` under `[projects."<path>"]`.

## A reading says PARSER MISMATCH

The client rendered a panel that no longer carries the labels the parser expects,
which usually means the client updated. This is reported rather than guessed at,
because a wrong percentage is worse than no percentage: the guard ignores an
unreadable account instead of routing work on a number it invented.

`setup.py --check` prints the installed version next to the version second-wind
was set up against. If they differ, that is the first thing to look at. The
parsers live in `scripts/claude-usage.py`, `codex-status.py`, `grok-usage.py` and
`cursor-usage.py`, each with fixtures under `tests/fixtures`; adding the new
wording to the fixtures and the pattern is the whole fix.

## A row reads as idle on an account that has been used

A Codex panel can print a window belonging to one model beside the plan's own,
and the plan decides where it goes. Pro Lite puts a heading of the model's name
after the plan's week and the model's windows beneath it; Plus puts the model's
name in front of a label, above the plan's windows. Both are read per owner, so
the columns carry the plan's figures and the model's week is shown at the end of
the row under its own name.

Before 15 September 2026 the reader took the last line carrying each label. On
the Plus panel that happened to be right, and on Pro Lite it reported a week a
quarter spent as untouched, on an account that had been used all week. If a row
looks too clean, run `setup.py --verify <role>`, which reads the panel live and
prints it beside the figures taken from it. Every figure under `read` should
follow from the panel above it; where one does not, the parser has met a panel
it does not know, and the panel text is the whole bug report.

## A reading says LOGIN EXPIRED

Sign that client in again. For a Claude profile, `claude auth login` in that
profile repairs the CLI credential without touching the desktop app's.

If this keeps happening to your primary account every day or two, it is the
shared-credential problem: a background reader and the desktop app taking turns
on one credential log each other out. The cure is the optional reader profile, a
third Claude profile signed into the same account, used only for reading:
`setup.py --write ... --reader ~/.claude-usage`.

## The dashboard cannot read the account the desktop app is signed into

The Claude desktop app runs status line scripts, but its payload carries no
`rate_limits` object: measured on 11 September 2026 it held `context_window`,
`cost`, `model`, `thinking`, `fast_mode`, `session_id`, `transcript_path`,
`version` and `workspace`, and nothing about plan limits. A terminal session on
the same profile does supply them. So the status line route cannot read an
account whose only session is in the app, whatever its credentials, and the app
keeps its own credential private besides. The account needs a Claude Code
sign-in of its own in some profile. See NO CLI SIGN-IN below.

Use `claude auth login --claudeai`, not `claude setup-token`. The token flow
asks for `user:inference` alone, and the usage panel needs `user:profile`: a
token from it authenticates and then reports API usage billing with no plan
windows at all.

## A reading says NO CLI SIGN-IN

That profile has no Claude Code credential of its own, which is a different
fault from an expired one. Run the command the status line prints, which is
`claude auth login` for the default profile and
`CLAUDE_CONFIG_DIR=<profile> claude auth login` for any other.

The reason it is worth its own status: the Claude desktop app holds its
credential itself and hands it to the session it starts, over a socket rather
than through the keychain. So an account can be signed in in the app, with the
app's own sessions working perfectly, while every profile on disk reports
`loggedIn: false` and no separate reader can borrow that credential. Reported as
an expired token this reads as the tool being broken, because the person looking
at it is signed in.

Team and enterprise seats hit this more than personal plans do, because a seat
carries fewer concurrent Claude Code credentials, so a sign-in in one place can
retire the copy somewhere else. A profile that has been reading for a week and
then stops, with no expiry in sight, is usually this.

When a reader profile is configured, the role's own directory is tried behind
it, so only a role with no signed-in profile at all reports the fault.

## A profile says it is signed out, but it is signed in

Almost always `CLAUDE_CONFIG_DIR` set to `~/.claude`. Unset it for the default
profile. See `setup.md`.

The desktop app and CLI keep separate credentials for the same profile, so the
app can work while the CLI's keychain entry is expired or empty. `claude auth
status` under that profile's `CLAUDE_CONFIG_DIR` is the answer that settles it;
what the app shows is not evidence about the CLI.

## The sign-in put the wrong account in the profile

The sign-in completes against whichever account the browser already holds and
ignores the `--email` hint. Back up `~/.claude.json` first, open the consent URL
in the right browser profile yourself, and check `auth status` afterwards. Full
recipe in `setup.md`.

## Nothing refreshes on its own

```bash
python3 "$SW/scripts/setup.py" --check | grep -i launchd
sh "$SW/scripts/usage-refresh.sh" --force
```

The launchd agent runs `usage-refresh.sh --if-claude-running` every 15 minutes,
and that flag makes it exit at once unless a `claude` process or the desktop app
is running, or while the Mac is in a dark wake: asleep, woken for a few seconds
with no display and often no network. So an idle or sleeping machine refreshing
nothing is correct behaviour. A refresh
lock older than three minutes is discarded automatically. If the agent is written
but not loaded, rerun `setup.py --write`.

## The scheduled refresh never runs

`~/.second-wind/log/launchd.err` fills up with one line per attempt:

```
/bin/sh: /Users/you/Documents/second-wind/scripts/usage-refresh.sh: Operation not permitted
```

A LaunchAgent has no permission for `~/Documents`, `~/Desktop` or `~/Downloads`,
so it cannot read a skill installed in one of them, whether directly or through a
symlink, and the run dies before its first line. Hooks are unaffected: they run
inside Claude Code, which does have that permission, which is why an on-demand
refresh works while the scheduled one never has. So setup mirrors the refresh
script, `swlib`, the four readers and the model picker into
`~/.second-wind/runtime`, a folder launchd can always read, and points the agent
there. The mirror is refreshed by `--write`, by `--check`, and by every
hook-triggered or manual run of the skill copy, so an edited reader reaches the
schedule on the next refresh. `setup.py --check` shows it as the `runtime mirror`
row. Granting anything Full Disk Access is not needed and does not fix it.

## The status bar is blank, or shows no percentages

In a terminal the status line only appears after a Claude Code restart, and the
limit figures only exist once the account has had a reply. The desktop app runs
no status line at all, which is an open issue with Claude Code; there the session
brief is the surface, and `setup.py --accounts` is the explicit check.

No readable figure means the guard stays quiet. That is deliberate.

## A browser crashes when a worker runs

Expected, and already handled. A Codex worker is always sandboxed, because the
runner passes its own sandbox flag in both review and work mode and a
command-line sandbox overrides `sandbox_mode` in the user's Codex config. A
sandboxed process cannot reach the window server, so Chrome aborts at startup and
macOS shows a "quit unexpectedly" dialog. The runner prepends a line to the
prompt telling the worker not to attempt browser work.

Keep browser QA, screenshot verification and any CDP, puppeteer or playwright
step on the primary session. Do not "fix" this by turning the worker's sandbox
off: that trades a dialog for unrestricted disk access. If a project has its own
browser QA harness, say in that project's instructions which runtime may run it,
because the worker reads those instructions and will otherwise follow them
straight into the crash.

## A delegation exited zero but nothing happened

The likeliest failures are a bad flag and a refusal that reads like prose. Both
leave a normal-looking reply. Read the reply, not the exit code:

```bash
python3 "$SW/scripts/report.py" 7
```

The runner warns when a worker exits zero and returns nothing, and exit 124 means
it was killed on the timeout (`timeout_seconds`: 600 in a config setup wrote, 7200
when the key is absent). Exit 75 means the account is out of allowance: either
its last reading said so and nothing was sent, or the vendor refused the run.
Choose another account, or pass `--ignore-usage` if the reading is wrong. In `--work`
mode, verify the artefact yourself.

Exchange files are capped at 200 KB and pruned after 30 days. The ledger line
stays for good, so an old month still says what was delegated even when the body
has gone.

## Grok fails or charges the wrong product

Never set `XAI_API_KEY`. It selects the separately paid `api.x.ai` developer API
instead of the SuperGrok or X Premium+ consumer allowance. The runner removes the
variable before every Grok delegation.

Grok work is `grok --output-format json --permission-mode bypassPermissions
--prompt-file FILE`; review swaps the permission flag for `--tools Read,Glob,Grep
--disallowed-tools Write,Edit,Bash --no-subagents --disable-web-search`. Grok
`/usage` has a weekly window only.

## Cursor writes during a review

`--trust` is not a read-only setting. It only skips the workspace trust prompt,
and it wrote a file during live testing. Review must use
`cursor-agent -p --trust --mode plan`.

Headless work can authenticate with `CURSOR_API_KEY`, but the usage reader needs
the interactive `cursor-agent login`. On-demand may report unavailable even when
credit exists.

## `agent` opens the wrong client

Cursor's installer removes `~/.local/bin/agent` before taking that name, which
can delete Grok's alias. Use `grok` and `cursor-agent` explicitly. Reinstalling a
generic alias only makes the collision recur.

## Handover will not fire

In order: the level is `relief`; `failover.enabled` is true; there is no
`~/.second-wind/no-failover` file; the primary reading exists, is under an hour
old and carries no fault status; and the percentage is genuinely at or over the
threshold. The guard ignores a reading older than an hour because the window may
have reset since, and it ignores one whose status is `TRUST PROMPT`,
`LOGIN EXPIRED` or `PARSER MISMATCH` because the figures behind it describe
nothing. It never runs on the secondary profile.

To force it regardless, write `secondary`, `codex`, `grok`, `cursor`, `both` or
`all` to `~/.second-wind/mode`. A bare word there applies to every session.
Remove the file to go back to usage-based handover. The picker and the chat
command write JSON instead, into `~/.second-wind/routes/<session_id>.json`, which
can also carry a model and an effort; every form is read. A route armed from the
desktop app writes that JSON with `"source": "desktop"`, and stays until a real
model is picked in a terminal or `route.py --clear` removes it.

## "Model isn't available" after picking a route

The routing hook is not installed, so the pseudo-model id was treated as a real
one and the switch went through to the API. Run `setup.py --check`: it lists a
`primary PreModelSwitch` line, which says `MISSING` when the hook is not in
`settings.json`. Rerun `--write` to install it, then **restart Claude Code**,
because settings are read at session start.

From the desktop app the message means something else: its model menu runs no
PreModelSwitch hook for a typed id, so a typed `second-wind/...` or
`claude-personal` becomes the session's model. At level relief the prompt guard
catches that at the next prompt. It finds the typed name in the app's own session
file, arms the route, and refuses the prompt with "routing to ... is armed for
your next tasks", which asks you to pick any normal model from the menu and send
the message again. The route stays armed once you do.

If the old API error appears instead, the guard is not there to catch it.
`setup.py --check` lists a `primary UserPromptSubmit` line, which says `MISSING`
when the hook is not in `settings.json`, and is absent altogether at the reviewer
and worker levels, which do not install it. Rerun `--write` and restart.

A route that is refused with "the next tasks route to ..." is the hook working:
the block is the mechanism, not a fault.

## A worker says a model is not supported, or needs a newer version

Check the selected account's catalogue first. Availability varies by plan,
workspace and client. `models ACCOUNT --reset` restores the client's settings
after an intentional change of preference. A separate vendor setting can
still select an unavailable model. Inspect its reported source. If the client
names a minimum version, check which executable your PATH selects.

For Codex, `setup.py --check` prints a `codex version gate` row. It compares the
codex on PATH, which is the one the runner starts, with the newest client this
machine has seen: the `client_version` each Codex home's `models_cache.json`
records from its last fetch, and the CLI inside the ChatGPT desktop app. A row
that says `BEHIND` comes with a warning giving the update line, run through the
npm that installed the codex on PATH so the new version lands where PATH will
find it, or `brew upgrade codex` when Homebrew installed it.
Codex also runs an app-server daemon from each home's `packages/app-server-daemon`
that can be newer than the CLI that started it, so a new release often shows up
in that home's cache first, sometimes before any model needs it.

For a Claude worker, `setup.py --check` prints a `claude version gate` row the
same way. It compares the claude on PATH with the builds of Claude Code the
Claude desktop app has downloaded and finished checking. `BEHIND` gives the line
for however that claude was installed: the npm that installed it, `brew upgrade
claude-code`, or `claude install <version>` for the native build, because
`claude update` only moves to the newest build on its channel. Run
`second-wind models NAME --refresh` for a single Claude profile to see
update notices in the native menu. Check `/model` directly if the list is
partial. Menu labels alone never become model IDs in a route.

## A route seems to apply to the wrong chat

Run `python3 "$SW/scripts/route.py" --show`. It lists **every** armed route with
its session id, label and age, and marks the one that applies here, so two chats
routed to different places can be seen side by side.

Each session's route is its own file, `~/.second-wind/routes/<session_id>.json`,
and `~/.second-wind/mode` holds the one route somebody armed for every session
with `--all`. A session's own file wins over the global one. So a chat routing
somewhere nobody chose in it is almost always that global route: clear it with
`route.py --clear --all`, which leaves the per-session ones alone.

If `--show` names a session id you do not recognise, that route is another chat's
and this one is not affected by it. Routes armed before this store existed all
sat in `mode`, which is why arming a route in one chat used to change another.

## A route is armed but nothing routes

A route belongs to the session that armed it. An ambiguous folder or missing
session ID stops a scoped change. Use `--session ID` for the intended chat.
Only choose `--all` when you want every session to follow it. Run
`python3 "$SW/scripts/route.py" --show`: it names the session id each route was
written for and says `Applies here: yes` or `no`. `no, it was armed in another
session` means exactly that, and the fix is to arm it here with
`route.py --set <worker> --here`. A route more than 12
hours old is ignored and its file deleted on the next read, so `--show` no longer
listing it is the expected end of a route nobody cleared.

Two other reasons a route does nothing: `~/.second-wind/no-failover` is present,
or the level is not relief, so the UserPromptSubmit guard that reads the route is
not installed. `setup.py --check` lists it.

## A route says the worker is not connected

The hook only writes a routing override for a worker the config has enabled, so
picking `second-wind/grok` with Grok off is refused rather than recorded. Turn
the worker on with `--write --grok on`, or pick a different route. `--check`
lists every worker and its state. Typed into the desktop app the same case reads
"... is not connected, so it cannot take the work", and the prompt is refused
because it could not have been answered on that model either.

## The model picker rows are wrong or stale

The refresh adds routing rows with the most recent reading when you opt in
with `--model-picker on`. The first 2.0 refresh restores built-in models and
update notices for existing users. It skips a custom `modelPicker` without
the `_second_wind` marker and skips symlinked settings. `model-picker.py --print`
shows a compact usage summary. `model-picker.py --off` removes our own key.

Setting `--model-picker off` at `--write` stops the refresh rewriting the rows
and removes the key when it carries our marker. `model-picker.py --off` does the
same by itself.

## Settings changes do not take effect

Claude Code reads `settings.json` at session start. A hook, status line or picker
row added by setup while a session is running appears in the next session, not
this one. Restart before concluding something is broken.

## Undo everything

```bash
./install.sh --uninstall        # from the checkout; lists what it removes, then asks
rm -rf ~/.second-wind            # only if you also want the config and history gone
```

`install.sh --uninstall` works even when the skill folder has already been
deleted. Run it **before** removing `~/.second-wind`, because any status line it
replaced is stored there and is put back from there.

It removes the skill folders, our hooks, status line and model picker key,
restores the previous status line, unloads the refresh agent, and stops the Grok
Bot bridge for good, with its stored key and script copies. It does not roll the whole settings
file back; setup left a timestamped copy beside the original, so a full rollback
is a manual file copy. It prints the two workdir trust entries to delete by hand,
because editing those files while a client is running risks corrupting them.

Your accounts, their logins and their own settings are untouched throughout.

## Muse

Use `./wind muse doctor` to inspect the existing app window. It does not
send a message. The [assistant guide](assistants.md#muse-on-macos) explains
the name check, side chats, permission decisions and unsent drafts.

| Symptom | What to do |
| --- | --- |
| Accessibility unavailable | Check the permission for the app that launches Second Wind. You can use `muse draft --prompt-file task.txt` locally without granting access. |
| Unrecognised screen | Bring the target chat into view. Check for a dialog or sign-in page. Review `muse ACCOUNT screen` locally for layout details. |
| Draft, busy chat or assistant mismatch | Leave the existing text intact. Wait for the correct assistant and an idle composer. |
| Waiting for approval | Review the request yourself in Muse. Second Wind cannot approve it. |
| Pending, uncertain, timeout or interrupted | Use `muse check --wait 30`. If necessary open the tagged chat manually. A streaming reply may change in place. Never automatically resend. |
| Unread or abandoned job | Collect unread text first. `muse drop` abandons local tracking only. It cannot cancel a remote action. |

## Grok Bot

Run `./wind grokbot doctor --bot NAME` for a configured legacy destination.
See [Grok Bot recovery](assistants.md#grok-bot) for the app draft alternative.

| Symptom | What to do |
| --- | --- |
| HTTP 404 after a valid identity check | Automatic conversation access is unavailable at that route. Keep saved cursors. Use an unsent draft for new work. |
| HTTP 401 or identity mismatch | Verify the dedicated key source and expected owner. Do not paste the key in chat. |
| No saved conversation | The doctor can only verify the key. Confirm the exact existing name in the app before any authorised send. A misspelling can create an empty bot. |
| Earlier turn or unread reply | Use `grokbot check --bot NAME --wait 30`. To inspect other turns, use `grokbot read --bot NAME --last 5`. Handle the resulting text privately. |
| Timeout or uncertain delivery | Keep the local record and inspect the conversation. Check again without sending. An empty reply is insufficient evidence that a message failed to arrive. |
| Worker errors | Use `bridge status` and check the [upgrade procedure](bot-bridge.md#check-an-existing-worker-before-upgrading). A poll can execute work. |

`grokbot drop --bot NAME` abandons local tracking after inspection. It refuses
unread text. `grokbot interrupt --bot NAME` requests remote cancellation.
Neither action is a connection test.
