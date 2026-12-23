# Muse and Grok Bot

Both assistants can act through connected services. Give them only the context
they need. Show any message you composed to the person who authorised the task
before sending. A review asks the assistant to report only. It cannot enforce
the permissions of an external app.

The examples use the installed launcher. From the repository you can replace
`"$SW"` with `./wind`.

```sh
SW="$HOME/.second-wind/bin/second-wind"
```

## Muse on macOS

### First connection

1. Open the signed-in Muse app, unlock the Mac and leave one chat visible.
   Finish or save any draft yourself. Resolve any approval card in the app.
2. Run `"$SW" muse doctor`. It inspects the existing chat without opening
   another window, changing the chat or sending a message. It also works
   before you configure an account.
3. If prompted, decide whether to allow the **app running Second Wind** under
   System Settings → Privacy & Security → Accessibility. A terminal and a
   coding app can have different permissions. Reopen the calling app if
   necessary. You can always use a manual draft instead.
4. Replace the example name below with the assistant's exact display name.
   Setup checks the window before saving the profile.

```sh
"$SW" muse setup --account muse --assistant "Juniper"
"$SW" muse doctor
"$SW" run muse --review --dry-run
```

A name match checks the visible assistant. It cannot verify the human account
behind the app. The bridge recognises the assistant button in Muse 17 and the
portrait label in Muse 18. With a generic portrait in Muse 18.2 it checks
the adjacent assistant header. A redraw discards the incomplete snapshot.
Only the read can repeat. A matched assistant and a protected draft appear
together in status, and the draft still blocks sending.
On Muse 20, doctor can show both the currently visible chat and the
destination for the next request. The bridge checks the destination before
typing and before sending. It keeps the private chat address out of reports.
The bridge uses macOS Accessibility and leaves your
clipboard alone. Changes to the app layout, labels or language can stop it.
You need a live, unlocked desktop. Avoid interacting with Muse during a handoff.

### Verify the connection

After setup, run `"$SW" muse test` to preview the check offline. The preview
shows the selected assistant and the request for an exact reply. Only run
`"$SW" muse test --send` if you want a real check. It uses Muse allowance
and always opens a fresh side chat, even with a saved Main chat preference.
It sends a fixed message with a random ID and no workspace content.

The test allows up to 150 seconds for startup and 30 seconds for the
reply. Use `--wait 45` to limit the whole test to 45 seconds, including
startup. A short limit can expire before Muse finishes loading.

The expected reply is `OK` followed by that ID. A mismatch returns exit 4
without printing the unexpected text. A late reply can still be verified
with `"$SW" muse check --wait 30`. Keep the original chat and avoid a
second send.

### Find the conversation in a browser

Run `"$SW" muse link` with the Mac app available. Open the private link
in a browser signed in to the same Muse account.

Muse search can miss an older message. When a reply settles, Second Wind
checks that two views of the original tagged turn show the same thread
address. It saves the conversation ID in the local mode-600 receipt for
that account, assistant and message. It discards query parameters and
fragments. `link` checks the assistant in the app before returning the saved
address. This works even if the chat was renamed. Without a saved ID,
Second Wind can briefly switch chats to verify the tagged message and
address in the app.

If the app is closed or unresponsive, run `"$SW" muse link --saved`.
It uses the private receipt without launching Muse or checking the current
sign-in. It requires a settled side chat with a verified ID and the same
profile and assistant. Only open the link in the intended account.

Both lookups send nothing and leave pending replies for `muse check`.
Main chat has no separate thread link. Older clients that hide the address
cannot provide a verified link.

If two side chats have the same title, `muse link` and `muse check` can
use the search box in the Muse 20 sidebar. Second Wind enters only the
eight-character ID from the saved message tag. It requires a pinned
assistant, an empty search box and one stable result with the original
title and tag. It then verifies the user message in the actual chat
and clears its own search. A draft or an existing search stops the lookup.

If the title changed or the match is unclear, open the original chat in
Muse. Search Side chats for the ID inside `[second-wind 1234abcd]` in your
request, using your own ID in place of `1234abcd`. Open the result that
starts with the tag, clear the search and run the command again. If search
returns nothing, use the original side chat in the Mac app. `check` needs
the live conversation to collect a reply, even with a saved address.

### Send once and collect later

After checking the destination and authorising the contents of `task.txt`,
choose **one** way to send. Running both sends two tasks.

| Goal | Command |
| --- | --- |
| Wait for the reply | `"$SW" run muse --review --prompt-file task.txt --timeout 120` |
| Return when the prompt appears | `"$SW" run muse --review --prompt-file task.txt --detach` |
| Collect the last reply without sending | `"$SW" muse check --wait 30` |
| Inspect the chat currently on screen | `"$SW" muse read --last 5` |
| Prepare a manual review message | `"$SW" muse draft --prompt-file task.txt` |

New profiles use separate side chats. `--main-chat` targets the main conversation
for one request. `--side-chat` chooses a new side chat for one request. The
workspace option records where you asked from. Include the needed context
in the message. The app gets no automatic file attachment.

If the person explicitly wants all handoffs for a pinned assistant in the
same conversation, use `"$SW" muse setup --default-chat main`. This shares
the main chat's history. Run `"$SW" run muse --review --dry-run` to see
the destination before sending. Restore separate chats with
`"$SW" muse setup --default-chat side`. Changing the assistant resets the
preference. Never move a pending request or repeat it in another chat.

A detached receipt means the tagged prompt appeared in the chat. **The reply
is still pending.** `check` looks for that tag in the open or restored chat
and limits replies to the original turn. Bring a renamed chat into view manually. A streaming bubble can be returned
again when its text has changed. A new human turn ends the matching region.
If an untitled side chat cannot be reopened, bring the tagged chat into view
in Muse before checking again.

### When delivery is unclear

* **Still sending** can appear before Muse assigns a side chat title or
  web address. Bring Muse to the front and keep that chat visible. When the
  first command ends, run `"$SW" muse check --wait 60` to collect the reply.
  Leave the original request in place. Never send a second copy.
* **Message visible** means Muse displayed the tagged request. Look for an
  actual reply before treating the task as complete. If another caller is
  collecting it, let that caller finish. A **Try again** notice leaves the
  original request pending. Inspect it in Muse. Second Wind never presses
  the retry button or treats notice text as a reply.
* **A draft, busy chat or unknown screen** means you should inspect the app
  first. Second Wind checks the composer, assistant and conversation again
  immediately before pressing Send. It leaves unrelated drafts alone.
* **Loading side chats** means Muse has not provided the navigation controls.
  Earlier messages and even old chat buttons can still appear. The link,
  check and run commands allow up to 150 seconds for this screen to clear.
  A shorter task timeout still applies. Status and doctor report the
  current window immediately. If loading persists, check your connection
  and look for the same assistant on the [official website](https://muse.ai/).
  Sign in with the existing account. Return to the Mac app and check whether
  the latest messages and side chats have synced. Run `muse doctor` again.
  Web chat and the desktop bridge can recover at different times.
  Do not open a new account or duplicate a pending message.
* **Approval requested** means only you can allow or deny the action. Return
  to `muse check` afterwards. The bridge never answers an approval card.
* **Timeout, interruption or no usable reply** means inspect the delivery
  message and use `muse check`. A reply may arrive later. A long quiet period
  by itself is insufficient evidence that the assistant finished.
* **A lost connection during Send** leaves a recovery record. Check the tag in
  Muse before any further send. If the assistant changed, return to the
  original assistant to collect its saved reply.
* **An abandoned job** can be closed locally with `muse drop` after inspecting
  the conversation. It refuses to discard unread replies. It does not cancel
  work in Muse. Only use it when you intend to stop following that job.

For multiple configured assistants, use `"$SW" muse studio check --wait 30`
or `"$SW" muse check --account studio --wait 30`. Only one caller may operate
the Muse window at a time.

## Grok Bot

### Inspect the visible Mac chat

Open the intended chat in Grok Bot. Use the exact name on its heading.
The calling app needs macOS Accessibility permission. This check does
not open the app, select another conversation or read message history.

```sh
"$SW" grokbot doctor --desktop --bot "Assistant"
```

With a configured default bot, omit `--bot` to check that name. The
explicit name also works without legacy setup. `VISIBLE` means the bot
name matched and the message box was empty. Check the account yourself
before sending a draft. `LIMIT` reports the app's weekly cap and, where
recognised, its local reset time. The doctor reports a usage reset button
if one appears in the banner and never uses it. Wait for the reset and check again.
`BLOCKED` leaves any existing draft or approval untouched. All three
results concern the desktop app alone. The API and CLI have separate
checks. See [Electron accessibility](https://www.electronjs.org/docs/latest/tutorial/accessibility).

### Recommended manual handoff

The [official app link](https://docs.grok.com/grok-bot/deep-links) fills in a
draft for the primary bot or a bot identified by its Share link. It requires no
API key, account setup or conversation route. The link **contains your text**.
Keep it out of public logs and issues.

```sh
"$SW" grokbot draft --primary --prompt-file task.txt
"$SW" grokbot draft --bot-id BOT_ID --prompt-file task.txt --open
```

Use the ID at the end of the app's Share link. The second command opens the
draft on macOS after checking the handler. Both commands leave Send to you.
Review text is limited to 1,000 UTF-16 units including the instruction.
Longer drafts are refused. Replies remain in the app. The handoff has no
automatic polling or ledger. Both draft commands also accept `--prompt-file -`.

### Existing automatic connection

The legacy conversation API can fail independently of authentication.
**A successful identity check does not prove that chat access works.**
An HTTP 404 on the saved conversation blocks automatic use. Keep your
cursors. Inspect the chat and avoid duplicating a possibly delivered task.
Switch to manual drafts for new work. Creating another key or changing hosts
is not an established fix.

```sh
"$SW" grokbot bots
"$SW" grokbot doctor --bot Assistant
"$SW" grokbot check --bot Assistant --wait 30
```

`bots` lists configured names. `doctor` verifies the key and uses a read-only
request for the saved cursor if one exists. A newly configured destination
reports **identity only, chat untested** because the older name lookup can
create an empty bot. `check` collects after the saved cursor. It never sends a
replacement prompt. A failed identity check leaves unread replies intact.
When the owner matched but the saved conversation could not be read,
`status --json` reports the identity match alongside the delivery failure.

If you already have access to the legacy route, configure the **exact existing**
bot names. Store the user API key in a dedicated environment variable or a
private mode-600 file. Never paste the key or an OAuth token into the command,
configuration, prompt or repository.

```sh
"$SW" grokbot setup --account grokbot --key-env GROK_BOT_API_KEY \
  --bots "Assistant,Research" --default Assistant
"$SW" grokbot doctor --bot Assistant
"$SW" run grokbot --bot Assistant --review --dry-run
```

An alternative to `--key-env` is `--key-file /absolute/path/to/private-key`.
Setup verifies the owner and stores the email. The account name may precede
any action, for example `grokbot team doctor --bot Research`. A live call is
`run grokbot --bot Assistant --review --prompt-file task.txt`. An incorrect
name can create an empty bot in the older service. Second Wind refuses to
send to a newly created session.

`grokbot read --bot Assistant --last 5` requests recent conversation text.
`grokbot interrupt --bot Assistant` explicitly asks the remote bot to stop.
`grokbot drop --bot Assistant` closes only the local record and refuses unread
replies. These are different actions. A local drop cannot cancel remote work.

## Reverse bridge

The [optional reverse bridge](bot-bridge.md) can start and resume Claude or
Codex CLI sessions from a specific bot. It needs separate, explicit permission
for the bot, accounts, workspace roots and allowed modes. For a desktop
review use [the direct command](bot-bridge.md#use-a-direct-desktop-review).
It works without the old API. `bridge status --local` lists recent direct
reviews. `bridge status` inspects an existing polling worker. `bridge poll`
can execute real work, and `bridge start` installs or refreshes a service.
Do not use either as a connection test.
