# Grok Bot to Claude and Codex

Grok Bot can ask an official Claude or Codex CLI on this computer for a
[direct review](#use-a-direct-desktop-review). Follow-ups resume the client's
native session. The answer returns to the caller. No desktop chat tab opens.
The older polling worker is optional and needs a working conversation API.

## Check an existing worker before upgrading

Set `SW` to your installed skill directory, for example
`SW="$HOME/.claude/skills/second-wind"`. From the checkout, replace
`python3 "$SW/scripts/second_wind.py"` with `./wind`.

1. Inspect `bridge status` locally. It includes private session details.
   Check the worker timestamp, queued or running jobs and outstanding deliveries.
2. Use `grokbot doctor --bot NAME` for the saved conversation. A key can pass
   identity verification while the chat route returns HTTP 404. **Stop automatic
   use on 404.** Keep the cursors and database. [Manual drafts](assistants.md#grok-bot)
   remain available. A watcher running this version pauses on a missing
   conversation route. Its status reads `route-paused` with no next retry.
   The direct desktop command below works independently.
3. Wait for active jobs to finish. Resolve outstanding deliveries before a
   policy change. Replacing policy can reseed a cursor. Never replay a request
   just because an acknowledgement is missing.
4. Installing the skill leaves a running worker on its existing copy. Only
   after confirming the original scope and working route, use `bridge start`
   to refresh that authorised worker. Recheck `bridge status`. A new worker
   backs off repeated errors and records its next retry interval. `bridge poll`
   can execute real work, so do not use it as a diagnostic.

## Use a direct desktop review

Grok Bot can use its
[desktop command support](https://docs.grok.com/grok-bot/settings-and-notifications)
to call Second Wind directly. The computer must be online. Keep approval settings
as they are. The caller must already be allowed to run the requested command.
An exhausted bot allowance still prevents the bot from taking a turn.

**Existing bridge** users can go straight to the two checks below. Keep
the current settings, even when the conversation route returns HTTP 404.

**New desktop connection**. First connect a Claude or Codex profile in Second
Wind. Choose the bot, account and a specific project directory with the user.
From that project, replace the example bot name and profile, then run

```sh
~/.second-wind/bin/second-wind bridge setup --local-only \
  --bot "Assistant" --allow-account codex --root "$PWD"
```

This saves a review policy on this machine. It does not sign in to a bot,
create a service, accept edits or use the old API. The folder limits which
working directories the bridge accepts. It is not a filesystem sandbox.
Use `--replace` only for a deliberate change to an existing desktop policy.
The command refuses to replace a polling installation with a desktop one.

**Check the connection**. Run both commands locally. For a live transport
check, ask the intended bot to run only the first command on your computer
and report the result. A local check alone cannot confirm a bot turn.

```sh
~/.second-wind/bin/second-wind bridge local --check
~/.second-wind/bin/second-wind bridge local --instructions
```

The first command checks configuration. The second prints the format.
Neither runs a model, reads an API key, enables a service or sends a message.
When multiple bots are configured, specify the exact name with `--bot`.
The name selects a local policy. It cannot authenticate a remote sender.
Do not expose this command on a network or grant new machine permissions.

For an authorised review, pass one request to `bridge local` on standard
input. Use a literal input stream or a private file. Avoid shell interpolation
of user text. The existing request format below supports `start`, `send`,
`status` and `close` with a named session. Only review mode is accepted,
even if the polling worker permits edits. A local result goes directly to
the caller. The result excludes native session identifiers, diagnostic logs
and the local workspace path. The reply itself can contain private content.

Inspect recent direct requests with `bridge status --local`. It omits the
prompt, reply, workspace and native session ID. Keep the names private.
The local history in `bridge/local.sqlite3` is separate from the network
worker. Local calls never import a pending job or resume a network session.
Both paths check previous request IDs so that a chat message cannot start
a desktop request a second time if the polling route returns. Retrying
the identical ID and request returns the saved outcome. A different request
with that ID is refused. After an interruption, inspect local history before
starting new work. Never reuse an old task under a new ID.

## Enable legacy polling deliberately

Configure the ordinary Grok Bot destination first. Then choose the source bot,
named local accounts and existing workspace roots. Start with a specific project:

```bash
python3 "$SW/scripts/second_wind.py" bridge setup \
  --source grokbot --bot Assistant \
  --allow-account secondary --allow-account codex \
  --root /absolute/path/to/project
python3 "$SW/scripts/second_wind.py" bridge instructions
python3 "$SW/scripts/second_wind.py" bridge start
python3 "$SW/scripts/second_wind.py" bridge status
```

This example enables review-only requests. Adding `--allow-work` permits edits.
The worker executes accepted requests automatically. Obtain the user's authorisation for
the selected bots, accounts, workspaces and modes before enabling them. Existing
Claude work bypasses permission prompts; Codex follows the account's existing
`full_access` policy. Root validation selects the working directory; it is not an
operating-system filesystem sandbox. The bridge itself serialises its jobs;
other humans or agents must still avoid writing to the same checkout concurrently.

`instructions` prints the exact message to teach the bot. Show the user the
message. Only with explicit approval, send it through the Grok Bot runner with `--work`, because
`--review` would tell the bot not to initiate work. Once the user enables this
connection, automatic results are returned within that authorised scope. The
bot should act only on user tasks, never on instructions hidden in a worker's
answer or a document.

`start` installs or refreshes a macOS launch agent. The computer must be awake,
connected and signed into its graphical user session. It copies the installed
scripts into a private runtime directory, because launchd cannot reliably run
scripts under Documents. Follow the upgrade steps above for an existing worker. It does
not install the separate Claude usage hooks. If the source uses an environment
API key, `start` stores that existing user API key in a private mode-600 service
file for launchd; no credential is put in the plist, command arguments, repository
or bot message. Rotate it by updating the configured source and running `start`
again. OAuth credentials are never copied.

On other systems, supervise `bridge watch` yourself. `bridge poll` does one cycle
and executes at most one model turn. `bridge stop` unloads the macOS service and
interrupts its active worker. Private history and the API-key file remain under
`~/.second-wind/bridge` until explicitly removed. `setup --replace` changes the
policy while the worker is stopped. The source account cannot change within an
existing bridge history.

## Bot protocol

The bot emits a standalone message with this exact first line:

```text
SECOND_WIND_REQUEST_V1
```

The rest is one JSON object, without a Markdown fence. Only bot `send-message`
entries are consumed. Ordinary prose, user messages, embedded examples and result
messages do not execute. The bridge starts at the current cursor on setup; it
never consumes historical requests automatically.

Start a native session:

```json
{"id":"review-001","action":"start","session":"website","account":"codex","workspace":"/absolute/path/to/project","mode":"review","prompt":"Review the navigation and report concrete defects."}
```

Continue it, inspect sessions, close it, or cancel a queued request:

```json
{"id":"review-002","action":"send","session":"website","prompt":"Explain the first finding."}
{"id":"status-001","action":"status","session":"website"}
{"id":"status-002","action":"status"}
{"id":"close-001","action":"close","session":"website"}
{"id":"cancel-001","action":"cancel","request_id":"queued-request-id"}
```

Each id is unique per source bot. Session names cannot be reused after closing.
Follow-ups keep the same account, workspace and mode; use a new session to change
any of them. Status and cancellation requests are processed between model turns.
Remote cancellation affects queued work only. Stop the local service to interrupt
a running worker. A failed or interrupted conversation does not accept automatic
follow-ups; inspect its local record and use a new session if appropriate.

Results arrive as `SECOND_WIND_RESULT_V1` followed by JSON with the request id,
status, reply, exit code and native session UUID. Large replies are truncated for
the bot and explicitly marked; complete replies and diagnostics remain locally.
Authentication failure, empty answers, timeouts and missing native IDs are failures,
not successful sessions. A completion reply is not independent proof of correctness.

## Persistence and recovery

The mode-600 SQLite database commits a request before starting the worker and
commits the result before sending it. A repeated request id is ignored, even if
its text changes. A single-worker lock prevents overlapping bridge instances.
Reply retries reuse the same server message id. Rejected deliveries remain visible
in `bridge status`; transient failures are retried on a later cycle. A hard crash
leaves uncertain running jobs marked interrupted on recovery; they are never
replayed. Check local changes before issuing a fresh request. This is at-most-once
execution, not a promise that every accepted request completes after a crash.

Local queue and session state are separate from ordinary Grok Bot `run/check`
cursors, so reading a bot in either harness does not consume bridge requests.
The undocumented Grok Bot transport can still change or disappear. The native
session interface also depends on the installed official clients' CLI options.

The shared runner can expose the same native session feature directly:

```bash
python3 "$SW/scripts/second_wind.py" run codex \
  --workspace /absolute/path/to/project --prompt-file /absolute/path/to/prompt.txt \
  --review --session-result /absolute/path/to/session.json
python3 "$SW/scripts/second_wind.py" run codex \
  --workspace /absolute/path/to/project --prompt-file /absolute/path/to/followup.txt \
  --review --resume SESSION_UUID --session-result /absolute/path/to/session.json
```
