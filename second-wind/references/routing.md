# Routing in Claude Code

`/second-wind` asks three questions and writes one file. This is what the
answers mean and what the files hold.

## The command

| Typed | What happens |
|---|---|
| `/second-wind` | The picker: destinations, then presets, then review or full access. |
| `/second-wind off` | `route.py --clear`. Back to usage-based handover. |
| `/second-wind <text>` | Does the job now on the worker the words name, or the one with the most headroom. |

In the desktop app the picker is the only way to route: its model menu shows no
rows of ours and fires no hook for a typed id. Typing `second-wind` where a model
goes gets a one-line refusal telling you to use the command instead.

## The destination question, and its four options

AskUserQuestion takes **at most four options**, and "Keep it here" is one of
them. Putting "Keep it here" and four workers in one question silently dropped
the fourth: in a live test Cursor never appeared, so a connected destination
could not be chosen at all.

So the first question is:

| Slot | Option |
|---|---|
| 1 | **Keep it here** |
| 2 | The connected destination with the most headroom |
| 3 | The next one, if there is room |
| 4 | The third destination, or **Another destination** when more are enabled than fit |

**Another destination** leads to a second AskUserQuestion listing the workers
the first page could not show. With three or fewer destinations enabled they all
fit beside "Keep it here", and there is no second page.

Two rules for the first page. The **recommendation stays there**, so the advice
and the options agree. And every destination is shown in the card or table
before the question is asked, because the question cannot list them all: the
options are how to choose, not the full inventory.

## Presets, per subscription

Use `route.py --destinations` to see the actual rows for this installation.
There are up to four suggestions per worker. A configured `picker.models` list
takes precedence. `default` means the picker sends no model override.

* Codex uses the selected profile's catalogue, including its own supported
  effort levels. Run `models ACCOUNT --refresh` first. A profile without a
  catalogue falls back to `default`. Never assume that the same model or
  reasoning level exists in every workspace.
* Claude can use the exact model IDs returned by a permitted probe. A probe
  sends real prompts. Before choosing an unverified preset, confirm that the
  client and account support it.
* Grok can use the client model with high or medium reasoning effort.
  Cursor includes variants in its model ID and has no separate effort option.

For a manual override, pass `--picker-models codex=MODEL/LEVEL,codex=default`
with the desired IDs as part of a full wizard write. This controls suggestions.
`models ACCOUNT --set MODEL` changes the account preference itself. See
[configuration](config.md) for both settings.

## Keeping the work here

Keep work in the current session without arming a new route. A calling skill
cannot change this session's model. Check the actual choices in `/model` and
`/effort`. If a route was already armed, use `/second-wind off` and verify the
result with `route.py --show`.

## The route files

One file per session, `~/.second-wind/routes/<session_id>.json`, written by
`route.py` and by the two hooks and read by the prompt guard and the session
brief. `~/.second-wind/mode` holds the one route meant to apply everywhere: a
bare word, or JSON saying `"session_id": "*"`. Never write either by hand.

Both shapes hold the same fields:

| Field | Meaning |
|---|---|
| `worker` | `secondary`, `codex`, `codex2`, `codex3`, `grok` or `cursor`. |
| `model` | Passed to the runner as `--model`. Null means pass none. |
| `effort` | Passed as `--effort`. Null means pass none. |
| `mode` | `review` or `work`, passed as that flag. Absent means the configured default. |
| `set_at` | Epoch seconds. A route more than 12 hours old is ignored and deleted. |
| `label` | What the brief and the guard call the destination. |
| `source` | `chat`, `desktop`, or absent for the model picker. |
| `session_id` | The session the route applies to, matching the file name. `"*"` in `mode` means every session, and so does an absent one in an older file. |

**One file per session is the point.** Every route used to land in
`~/.second-wind/mode`, so arming one in a second chat overwrote the first: a
desktop arming replaced a picker route somebody was already using. Now a route
applies only in the session that armed it, and two chats can each be routed
somewhere without touching each other.

The guard reads the current session's file first and then the global route.
JSON routes expire after 12 hours. A legacy bare word in `mode` remains global.
`--here` prefers `CLAUDE_CODE_SESSION_ID` and can use a unique matching chat
in the desktop store. Missing or ambiguous session IDs leave routing unchanged.
Use `--session ID` for a specific chat. Only explicit `--all` arms a global route.
A picker event without a valid session cannot change a global route.

## route.py

```bash
python3 "$SW/scripts/route.py" --destinations
python3 "$SW/scripts/route.py" --set codex --here
python3 "$SW/scripts/route.py" --set personal --mode review --all
python3 "$SW/scripts/route.py" --show
python3 "$SW/scripts/route.py" --clear
```

`--here` is the default scope; `--all` writes the global file and says so out
loud in its confirmation, and `--session ID` takes an id you already have.

`--show` lists **every** armed route with its session, label, model, effort,
age, file and whether it applies here. That is the first thing to check when a
route seems to do nothing, or to apply to the wrong chat.

`--clear` clears this session's route, and the global one when that is what was
routing here. It never removes another session's route on a guess: when nothing
can name this session it lists what is armed and asks for `--clear --session ID`
or `--clear --all`. Picking any real model in the terminal picker clears this
session's route the same way.

## The model picker, in a terminal only

`/model second-wind/personal`, or `/model second-wind/codex/MODEL/LEVEL`, routes
as well. The switch is refused on purpose: the session keeps its model and the
next tasks go to that worker through the runner, scoped to that session. Picking
any normal model clears that session's route and leaves every other one alone.
`--model-picker on` adds route rows alongside the built-in models, and
`--picker-routes` adds parameterised ones. Existing custom pickers are left
alone. In that case type the route directly or use `/second-wind`.
