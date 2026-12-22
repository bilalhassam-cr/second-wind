# second-wind

A publishable skill for Claude Code and Codex. Everything here ships to strangers, so two rules
govern the repo.

## Hard constraints

- **No personal data.** No real names, email addresses, employers, account
  identifiers or machine-specific paths in any file. Config carries all of that at
  runtime. Check before every commit: `grep -riE '<your-name>|<your-domain>' .`
  The reader fixtures use `user@example.com`; keep that exclusion in the CI grep.
- **Nothing that resembles a relay.** This runs official clients, one sign-in per
  account. Grok Bot is the exception: it has no client to run and uses Cursor's
  API with the user's own Cursor API key, created by the user, never a session
  or OAuth token. One account per key, with no relay or multiplexing.
  Muse has no client either: its official app is driven through its own window
  by the macOS Accessibility interface, with the app's one sign-in.
  Do not add token multiplexing, proxying or anything that presents one
  endpoint spending several subscriptions. That is the architecture that draws
  enforcement, and it would make the tool unpublishable.
- **Never read an OAuth token.** Usage comes from driving the vendor's own client
  and parsing its panel. Anthropic's February 2026 policy forbids using consumer
  OAuth tokens in any other tool. Slower is the price and it is the right price.
- **Failover hands over at a task boundary and says so.** Never silent, never
  mid-request. If you change that, you change what the tool is.
- **Readers never press a key at a dialog they do not recognise.** They stop and
  report `TRUST PROMPT`. Every keystroke is gated on a matched screen string, not
  on elapsed time.
- **Verify by test, not by reading.** Every claim in the README about behaviour
  was reproduced on a real machine. Keep it that way.
- British English, no em dashes.

## Layout

`second-wind/` is the installable skill. `install.sh` copies it into a skills
directory, or symlinks it with `--link` when you are editing it; both set the
executable bit on the shell scripts, `setup.py` and the hooks, which Claude Code
runs by absolute path. Nothing else needs one: the rest is imported by python3. `examples/` and
`README.md` are for GitHub only. Tests are `python3 -m unittest discover -s
second-wind/tests`, and CI runs them alongside compileall, shellcheck and the
policy greps.

## Known traps this code already handles

Do not "simplify" these away; each cost real debugging time.

- Grok Bot session lookup by name creates an empty bot when the name does not
  match the app. Refuse a newly created session before sending.
- Grok Bot routes answer on api.cursor.com and return 404 on api2. Cursor
  withdrew the official client from `@grok/agent-sdk` 0.2.29 on 23 October 2026.
- Grok Bot can return null `queued` and `inFlight`. Treat them as zero and false.
  A slow-starting bot can report idle before picking up a message; no reply
  without a busy turn means collect with `check`, never resend.
- Setting `CLAUDE_CONFIG_DIR=$HOME/.claude` breaks auth. Only set it for non-default profiles.
- A sign-in completes against whichever account the browser already holds and ignores `--email`.
- `jq '.x // empty'` returns empty for `false`. Booleans need `cfgbool`.
- `${1#~/}` tilde-expands the pattern. Quote it: `${1#"~/"}`.
- `codex login status` writes to stderr.
- `--approve-for-me` cannot be combined with `-s`.
- Codex needs `-o <file>` for its final message: without it the reply is buried in
  a whole session transcript, and filtering that transcript hides real errors.
- Codex 0.152.1 shows a directory-trust modal in an unknown directory, and on a
  trusted one spends ten to forty seconds starting MCP servers before it accepts
  `/status`. Setup pre-trusts the workdir; the reader waits rather than typing.
- A Claude session that was already running writes its own copy of the project
  list back on exit, dropping a trust entry written under it. Restart, then check.
- Claude Code reads `settings.json` at session start. Hooks, the status line and
  the picker rows only appear in the next session.
- Manage only a `modelPicker` key with the `_second_wind` marker. Keep
  `replaceBuiltInOptions` false to preserve native models and update notices.
- Never set `XAI_API_KEY` for Grok Build; it bills the separate developer API.
- Cursor's `--trust` is not read-only, and its installer takes the `agent` name.
- macOS has no `timeout(1)`; the runner has its own watchdog.
- A Codex worker is sandboxed and cannot launch a browser, because the runner
  passes a sandbox flag on the command line in both modes and that overrides
  `sandbox_mode`. The guard is decided from the flags, not measured, and nothing
  launches a browser to find out. The one exception is a role with
  `full_access: true` in work mode, which runs with no sandbox and no guard.
- macOS `/bin/sh` cannot parse a bare `)` in a `case` pattern inside `$( )`. The
  script still runs, and every line after the substitution in that block is
  silently lost. Compute the value into a variable first.
- The Codex desktop app owns `~/.codex` and rewrites `auth.json` on a workspace
  switch, keeping the same email and changing the plan. Each Codex role has its
  own `CODEX_HOME`; the drift check compares plan as well as account for Codex.
- From 0.158 Codex draws full screen and sends only the cells that change, each
  run placed by a cursor jump. Read in the order painted, a row arrives in
  pieces and a letter already on screen is never sent again, so the Codex
  reader parses the screen as shown (`ptyreader.render`) and looks for dialogs
  in both readings. A full-screen Codex gets no key unless its input line is
  on screen.
- Codex 0.159.2 and 0.160.0 ask "Trust this folder?" in a git folder, with
  "Trust and continue" already selected, so one Enter trusts it. Both wordings
  are in `TRUST`.
- Codex renamed its Pro plans in 0.158 and again in 0.160, and a bare "Pro" has
  meant two plans. The reader stores each plan under its first name
  (`plan_name`); taken as printed, every pinned Pro Lite read as a sign-in
  change. Behind its background server the panel names no address, so a Codex
  reading's account is unknown.
- Skip on the Codex update dialog leaves an "Update available!" notice above
  the input line. The words outlive the dialog, so a dialog is answered only
  while the input line is off screen; answering the words typed "22" into the
  composer and every Codex reading failed from 9 to 18 October 2026.
- Every open Claude app session writes the primary's reading each minute, with
  the windows from its own last response, so an idle session carries old
  figures. `statusline.sh` drops a reading that is lower than the one on file
  for the same window. Without a terminal sign-in the primary is read only this
  way, and `claude-usage.py` keeps that reading rather than asking for a login.
- launchd runs an overdue timer in a dark wake, when the Mac is asleep and has
  no display and often no network. Most refresh failures from 9 to 18 October
  2026 were Grok, Cursor and the second Claude failing together then.
  `--if-claude-running` skips a wake whose `pmset -g systemstate` has no
  Graphics.
- Claude 2.1.285 paints the last figures it fetched at once, of any age, says
  "Refreshing" and then repaints them or says "Showing last-known usage as of
  44m ago (rate limited ...)". Read at the first figure, those old ones were
  saved as current. The reader waits for the refresh to end and saves nothing
  when the figures are last-known. On 18 October 2026, after about fifteen
  forced refreshes in an hour, the server rate-limited the account for over an
  hour, and every reading in that time was last-known. An hour after the last
  fetch the tab drops the old figures and says only "Error: Usage endpoint is
  rate limited". Every failed form ends in an "r to retry" footer.
- A client that cannot reach its server says so where the panel would be. Each
  reader matches that wording and reports it, and the Claude reader presses
  Right only while nothing of the Usage tab is on screen: Right from a tab
  still loading moved it on to Config and Status.

- Muse draws a message near the visible part of the chat in full, as nested
  groups with no word for who said it except "You:" on the user's, and one far
  above it as a single line beginning "User message: " or "Assistant message: ".
  Both forms are read. A time, a notice and the audio player are not messages.
- A Muse side chat's row in the side list does nothing when pressed. It opens
  on Return while it holds the keyboard focus, and Return is posted to the Muse
  process alone, only after the row itself reports the focus and the message
  box is empty. "Main chat" does open on a press.
- Muse adds notes to a name in its side list: "Unread updates", an age such as
  "1m" and "More thread actions". "Main chat" takes them too, and for an hour
  on 17 December 2026 the chat read as an unknown screen because of it.
- Never ask a Muse row for its menu. It offers Rename, Archive and Delete, the
  rest of the page goes dark to a reader while it is open, and only Escape
  closes it.
- The Muse message box changes its label to "Message in <chat name>" once a
  side chat has a name. That label is also how the open chat is known.
- Two pieces of Muse text with no space between them are a line break only when
  the second starts below the bottom of the first. Beside it, it is a change of
  style, as in a bold word.
- Muse with its window closed still runs and reads as an app with no window.
  `open -g` brings the window back behind other apps, in the state it was
  closed in, which can be a preview dialog. A dialog is reported, never closed.
- The Accessibility reader copies every value it reads. A two-hour wait reads
  the window thousands of times, so each reading releases the one before it.

- agy's `-p` takes the prompt as its value; `-p=-` sends a literal dash. With
  stdin not a terminal and no `-p`, agy reads the prompt from stdin.
- agy keeps one sign-in per `HOME`, and the Gemini app's sign-in never reaches
  the CLI. A headless shell command is denied and the turn ends with an empty
  answer and a stderr notice, so Antigravity review tells the model to use its
  file tools; without that, Gemini Flash failed a review by reaching for `cat`.
- macOS finds no keychain under a substitute `HOME`, so agy's hourly token
  save under a separate-home account raised "A keychain cannot be found to
  store antigravity" every hour. The real keychain is no fix: agy names its
  item `gemini`/`antigravity` for every account, so a second account there
  overwrites the first. A home-local preference file is ignored, and a
  `login.keychain-db` placed in the home cannot be unlocked by password. agy
  uses its own file storage in an SSH session, so separate-home accounts run
  with `SSH_CONNECTION` set (`swlib.antigravity_home_env`).
- `agy -p /usage --output-format json` answers headless with every quota pool
  and costs no tokens, so it is the usage reader. Never probe agy's local
  server or reuse its OAuth client for quota: Google's terms warn against it.
- agy 1.5.3 decides from stdin alone whether it may start its browser sign-in.
  When silent auth fails (offline, or a token it cannot refresh) and stdin is
  not a pipe, print mode opens accounts.google.com in the browser and waits a
  minute; with a pipe it stops at once with "authentication required". The
  launchd timer handed it /dev/null, so a Google sign-in page appeared every
  fifteen minutes while the Mac was offline. The reader gives agy a closed
  pipe (`input=""`), skips the run while oauth2.googleapis.com is unreachable,
  and the timer re-reads hourly, not every tick: each run starts agy's server,
  its background updater and, without `--log-file`, a new log file under the
  account's home (1,600 of them by 9 Nov 2026). Verified with every stdin and
  session variant on 9 Nov 2026.

- Google retired Gemini 4 Argon and 3.8 Flash on 30 November 2026 and every
  job to both Antigravity accounts failed while health said FINE. `models.py`
  now reads every account's model list; health flags a retired model.
- A Claude alias resolves inside the client. Claude Code 2.1.312 still sent
  `fable` to Fable 5.1 when Fable 5.2 answered by its exact id, so the newest
  model is found by asking for the next id, never from the alias.
- `agy --log-file` is a global flag: `agy models --log-file X` is refused.
- Codex's models_cache.json is rewritten only when the client fetches, so its
  own `fetched_at` is the list's age, not the time the file was read.
- `claude auth status` said `loggedIn: true` for three days in November 2026
  while the usage tab said the login had expired. A sign-in is proved by a
  reading, never by the client's status command, so `login.py` reads again.
- A subscription that lapsed on its billing date read as a changed sign-in:
  same address, Pro Lite one reading and Free the next, and every job to it
  was refused until `--repin`. `settle_plans` accepts a plan change under the
  same address, except in the Codex folder the desktop app shares and except
  a plan another Codex role of that address is pinned to. Those two are a
  different workspace, which is the case the plan comparison exists for.
- The scheduled refresh runs a copy of the readers in `~/.second-wind/runtime`,
  because launchd cannot read `~/Documents`. A reader that imports a sibling
  the copy lacks dies on the import, on every run, and the forced refresh
  after a job hides it by succeeding from the skill folder. `card_json.py` was
  missing from 22 October to 10 November 2026. `RUNTIME_FILES` in swlib is the
  list, and a test reads every reader's imports against it.
- A crashed reader's first stderr line is "Traceback (most recent call last):".
  The status keeps the last line.
- `backup_once` keeps the original and five timestamped copies. The model
  picker runs on every refresh and takes the original only: with a copy per
  refresh, one machine held 3,200 copies of `settings.json`.
- The model picker rewrites the user's live `settings.json` from a timer. It
  re-reads the file before writing and leaves it alone if it changed.
- The runner forces a usage read after a job only when none was made in the
  last five minutes. One per job got an account rate limited.
- A hook or status line is ours by the file's content, or because the file is
  gone, never by its name alone. `notification.py` and `statusline.sh` are
  what most people call their own.
- Pruning matches the exchange file name. The log folder is the user's choice.
- The suite may run inside a Claude Code session, which sets
  `CLAUDE_CODE_SESSION_ID`. A test that runs `route.py` drops it.
- The installed skill on the author's machine is a link to this checkout, so
  an edit here is live at once. Work on a branch does not change that.

## Both harnesses

`second-wind/` is the single skill installed in both Claude Code and Codex.
`second_wind.py` owns delegation, account normalisation, migration and logging;
`run.sh` is a compatibility adapter to it. Both hosts use the version 4 config
and log under `~/.second-wind`. Additional accounts and aliases survive Claude
setup. `codex-wind/` contains only the old source-command adapter and migration
notice; it must not be installed as a second skill.

Run `python3 -m unittest discover -s second-wind/tests` for the complete suite.
Installer tests cover both hosts, detection, migration of the old skill folder
and source protection. Never migrate credentials; copy only account metadata
and exchange documents, keep originals, and refuse identity conflicts.

Cursor wrote in ask mode during the 20 October 2026 live test. Plan mode blocked
the same test. Codex review disables configured MCP servers because a shell
sandbox does not constrain an MCP process. Keep these behaviours in the shared
runner so the two hosts cannot diverge.
