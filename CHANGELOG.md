# Changelog

## 2.0.6 · 23 December 2026

* Muse search can lose a message it found earlier. When a reply settles,
  Second Wind saves the conversation ID in the private receipt after two
  matching views of the tagged turn. `muse link` checks the pinned assistant
  and can return the address without switching chats. `muse check` still
  reads the live conversation.
* Use `muse link --saved` for the last settled link while the app is
  closed or unresponsive. This offline lookup cannot verify the current
  sign-in. Pending untitled chats now explain how to handle Still sending.
* When Muse repeats a side chat title, `muse link` and `muse check` can
  use the short message ID in the app's sidebar search. Second Wind checks
  the original user message in the matching chat before returning a link
  or collecting a reply. It leaves an existing search alone.
* Muse can direct text to the field that has keyboard focus. Second Wind
  now checks focus and the empty field before entering a message or search
  ID. If the chat, assistant or draft changes, the handoff stops.
* When Claude Code redraws the same More models row, Second Wind waits
  for the menu to settle before expanding it. A changed selection or
  sign-in prompt still stops the check without choosing a model.

## 2.0.5 · 23 December 2026

* Muse can show an old conversation while it loads side chats for over
  a minute. Second Wind now waits up to 150 seconds for that specific
  loading screen to clear, even when Muse was already running. It checks
  the Mac session, assistant and chat controls again before continuing.
  A shorter task timeout still applies. Status and doctor stay immediate.
* A live Muse connection test now allows for startup separately from its
  30-second reply wait. An explicit `--wait` still bounds the whole test.
  The generic avatar in Muse 20 no longer counts as an assistant name.

## 2.0.4 · 23 December 2026

* The Grok Bot desktop check recognises the weekly limit after an app
  restart moves the notice inside a nested message panel. It ignores
  quoted notices in chat and leaves drafts untouched.
* Claude usage checks now wait for the prompt to settle and stop if a
  trust or sign-in screen appears. The reader only uses arrow keys when
  the settings tabs are visible. A slow start no longer suggests that
  an existing account needs onboarding.
* If the Muse app briefly stops answering a window read, `status` and
  `muse doctor` can discard the partial result and read the window once
  more within the original time limit. No launch, navigation, typing
  or sending is repeated.

## 2.0.3 · 23 December 2026

* Use `muse link` to find the last side chat in your browser. Second Wind
  checks the assistant, original message and thread address in the Mac app
  before printing a private link. It leaves unread replies for `muse check`.
* When Claude gives a retry time for its usage panel, scheduled and
  post-task checks wait until then. `usage` shows the wait separately from
  sign-in problems. The previous reading keeps its original age.
* Health reports now handle truncated characters in old failure logs.
  A damaged log line could hide a sign-in warning for a different account.
* The setup guide shows how to make the skill available from a second
  Claude or Codex profile while keeping each sign-in separate.

## 2.0.2 · 23 December 2026

* `muse test` shows an offline preview. `muse test --send` sends one
  fixed check to a pinned assistant in a new side chat. Only a matching
  reply confirms the connection. Use `muse check` to collect a late answer.
* Muse 20 can add “just now” to a side chat while it is being selected.
  Second Wind recognises that change, rejects ambiguous titles and checks
  the assistant beside the message box. When the app reports a chat page,
  Second Wind checks its destination before typing and again before Send.
  A receipt says when the prompt appeared in the app.
* Muse and Grok Bot now respect `--account` outside setup and refuse
  conflicting account names. The Grok Bot desktop check reports a usage
  reset button if the limit banner offers one. It never presses it.

## 2.0.1 · 23 December 2026

* The Claude Code reader supports the folded **More models** list in
  2.1.357. It checks the current keyboard action before expanding the list
  and reports partial results when the picker changes. Reading the menu
  keeps the selected model and uses no model request.
* Muse recognises the assistant header in 18.2, retries incomplete screen
  reads without repeating actions and waits for restored drafts. A retry
  notice leaves the original request pending. A visible message does not
  establish that the assistant replied. A sidebar stuck on Loading side
  chats in Muse 20 reports the missing controls and blocks another send.
* New Muse profiles still start in a side chat. A pinned assistant can use
  a [saved chat preference](second-wind/references/assistants.md#send-once-and-collect-later).
  Check the destination with `run --dry-run`. No automatic fallback sends
  a request into another conversation.
* Grok CLI distinguishes a confirmed subscription sign-in from a matched
  email address. Status reports assistant identity and delivery problems
  separately. On macOS, `grokbot doctor --desktop` checks the visible bot,
  message box and usage notices without requesting the chat history.
* Grok Bot can request a [direct desktop review](second-wind/references/bot-bridge.md#use-a-direct-desktop-review)
  from Claude or Codex. Existing users can check their policy with
  `bridge local --check`. New users can choose `bridge setup --local-only`.
  No bot API key or service is needed for a direct review. Local and polling
  sessions stay separate and share protection against duplicate requests.
* An updated polling worker pauses when the saved conversation route returns
  HTTP 404. Check `bridge status` before updating a worker. Installing this
  release alone leaves an already running worker on its current copy.

## 2.0.0 · 22 December 2026

### Start here

* Run `./wind` for an offline overview of your accounts, pending replies
  and next steps. The [setup guide](site/index.html) builds the commands
  for a first install or an upgrade. Open it locally in your browser.
* `init` and `add` record an existing sign-in. `login` targets one profile.
  New configurations default to review. `run --dry-run` previews a task
  without sending it. Use `--prompt-file -` to read from standard input.
* New Codex installs use the shared skills directory. Existing Codex paths
  and linked installs stay in place. Both hosts get the same launcher.
  The installer refreshes an existing private reader folder and the updater
  detects partial upgrades. See the [upgrade steps](README.md#already-using-second-wind).
* Version 4 account files work as they are. Preview a version 2 or 3 upgrade
  with `./wind upgrade-config --dry-run`. Applying it keeps a private backup.
  Existing work and full-access selections deserve a check before first use.

### Clients and models

* Codex reads identity, plan, allowance and available models through its
  app server. Separate homes keep separate choices. Account and plan
  mismatches stop a handoff. `LIMIT` reports an exhausted window and a
  known reset. A spent account stops before a worker starts.
* `models` supports account-specific effort, explicit overrides and `--reset`.
  Claude Code can show its native model menu and update notices without a
  model request. Testing exact IDs with `--probe-claude` uses allowance.
  Second Wind's optional picker preserves native choices and leaves a custom
  picker alone. Failed or old catalogues stay available for inspection
  without supplying current defaults. Past CLI replies and the interactive
  picker's update requirements appear separately.
* Antigravity uses the client's structured usage output where available.
  Independent homes, counters and login checks work across named profiles.
  The summary and Claude panel include named accounts.
* Status checks run concurrently. Terminal readers reuse unchanged screens
  and stop waiting once the client exits. Repeated delegations avoid
  rescanning the exchange directory on every call.

### Assistants and recovery

* Muse recognises current Mac send controls and checks the conversation,
  draft and approval state again before sending. Reads have bounded waits.
  An immediate reply, delayed stream or interrupted collection can be
  recovered with `muse check`. `--detach` reports pending delivery.
* Grok Bot checks the saved conversation as well as the key. An HTTP 404
  on that route still blocks automatic delivery. The reverse bridge keeps
  queued jobs and unsent results and slows down repeated failed requests.
* Both assistants have `doctor` and local `draft` commands. A draft needs
  manual delivery. A receipt alone does not establish a completed reply.
  See [assistant recovery](second-wind/references/assistants.md).

### Reliability and privacy

* Setup preserves aliases, account settings and symlinked configuration.
  Concurrent edits stop stale writes. A per-account access choice stays
  with that profile. Chat-specific routing fails closed on ambiguous IDs.
* Client environments exclude unrelated provider credentials. Codex review
  restricts extensions and external tools. A hung helper can no longer keep
  the runner waiting indefinitely on inherited output pipes.
* `history` separates failures, incomplete calls and pending handoffs from
  replies. Shared summaries obscure custom profile names. Keep raw JSON,
  personal notes and draft links private.

## 2026.11.10

Found by a review of the whole tool on 10 November 2026, with independent
reads by three other models.

### Fixed

- The scheduled Claude usage reader crashed on every run: the copy it runs from
  lacked a file it imports. A test now reads every reader's imports.
- A crashed reader reports the last line of its error, not "Traceback".
- The model picker no longer leaves a backup of `settings.json` on every
  refresh, and leaves the file alone if it changed while being read.
  Timestamped backups are capped at five per file; the original is kept.
- A delegation no longer forces a usage read when one was made in the last
  five minutes. Fifty jobs a day got an account's usage endpoint rate limited.
- Cursor's sign-in screen is reported as a sign-in fault.
- Log pruning removes only exchange files, not every old `.md` in the folder.
- Setup and uninstall remove a hook only when the file is Second Wind's own.
- The saved original status line is no longer overwritten by our own, and a
  moved install's status line is removed.
- `bridge stop` removes the launchd agent, so it does not return at login.
  Uninstall stops the bridge and removes its stored key and script copies.
- An Antigravity reading older than two hours is not drawn. A config holding
  only named accounts shows no primary row.
- A reset date is placed in the nearest year, so 31 December read just after
  midnight is not a year away.
- The terminal reader does not overwrite a newer status-line reading.
- `route.py --here` uses the session id Claude Code provides.
- A settings file that is a symlink is written through, not replaced.
- Hook commands are quoted when the skill path needs it.
- `run` without a mode flag uses `defaults.mode`, as documented.

### Added

- `health.py`: what needs you and the fix for each, with a line in the session
  brief when an account needs signing in again.
- `update.py`: check for a newer version and install it.
- `install.sh`: says what it found and what to do next, keeps the copy it
  replaces, and has `--dry-run` and `--uninstall`.
- Exit 75 from `run` when an account is out of allowance; `--ignore-usage`.
- `--version`, and this file.

### Changed

- Model presets name Fable 5.2 and Haiku 5.5.
