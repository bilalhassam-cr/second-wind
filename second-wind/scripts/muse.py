#!/usr/bin/env python3
"""The Muse account: send a task to the assistant in the Muse desktop app,
read its reply, and collect one that came later. The window work is in
muse_window; this file is the bookkeeping round it."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import signal
import sys
import time
from types import SimpleNamespace

import second_wind as sw
import muse_window


WAITING = {
    "retry": "Muse showed Try again for this message. Delivery may have failed. "
             "Inspect the conversation. Never resend automatically.\n",
    "approval": "Muse is waiting for your approval in its window. Allow or deny it there, "
                "then collect with check; never resend.\n",
    "moved": "Muse moved to another chat before the reply was read. Collect with check; never resend.\n",
    "waiting": "Message visible in Muse. Collect with check; never resend.\n",
}


def open_window(profile):
    return muse_window.Window(profile.get("assistant"))


def inspect_window(profile):
    """Read an existing chat only. Status must never start or reopen Muse."""
    window = open_window(profile)
    window.backend.prepare(launch=False)
    screen = window.screen(retry_interrupted=True)
    if not screen.ok:
        if screen.searching:
            raise muse_window.MuseError(screen.reason)
        if screen.loading_chats:
            if profile.get("assistant") and profile["assistant"] in screen.names:
                raise sw.DeliveryBlocked("Muse assistant matched. " + screen.reason,
                                         dict(status_of(profile), identity_verified=True), "loading")
            raise muse_window.MuseError(screen.reason)
        # Labels on an unknown page can include filenames and personal text.
        raise muse_window.MuseError("show a single Muse chat and close any dialogs, then check again")
    try:
        window.safe_to_act(screen)
    except muse_window.MuseError as exc:
        if profile.get("assistant") and profile["assistant"] in screen.names:
            reason = str(exc)
            blocked = "approval" if screen.approval else "busy" if screen.busy else "in_use"
            if screen.draft and not screen.approval and not screen.busy:
                reason = "Draft protected. Finish it or show an empty chat before sending."
                blocked = "draft"
            raise sw.DeliveryBlocked("Muse assistant matched. " + reason,
                                     dict(status_of(profile), identity_verified=True), blocked) from None
        raise
    return screen


def identity(profile):
    try:
        screen = inspect_window(profile)
    except muse_window.MuseError as exc:
        raise sw.WindError(str(exc)) from None
    return {"email": profile.get("assistant") or "not pinned", "authMethod": "Muse app window",
            "subscriptionType": "Muse", "identity_verified": bool(screen.ok and profile.get("assistant"))}


def state_path(profile):
    return sw.home_dir() / ("muse-" + hashlib.sha256(profile["_role"].encode()).hexdigest() + ".json")


def read_state(path):
    try:
        state = json.loads(path.read_text())
        if (isinstance(state, dict) and isinstance(state.get("open"), bool)
                and isinstance(state.get("connection_test", False), bool)
                and isinstance(state.get("title"), str) and isinstance(state.get("workspace"), str)
                and isinstance(state.get("tag"), str) and re.fullmatch(r"second-wind [a-f0-9]{8}", state["tag"])
                and type(state.get("seen")) is int and state["seen"] >= 0
                and isinstance(state.get("unread"), list) and all(isinstance(s, str) for s in state["unread"])):
            return state
    except ValueError:
        pass
    raise sw.WindError(f"Cannot verify Muse state at {path}. Inspect the chat before sending. File left intact.")


def thread_receipt(state, profile, thread_id):
    # Keep the ID local to this turn, account and pinned assistant. Detect
    # stale or mixed receipts without putting the name in the job record.
    scope = [profile["_role"], profile["assistant"], state["tag"], thread_id]
    return {"id": thread_id, "scope": muse_window.fingerprint(json.dumps(scope))}


def remember_thread(window, state, profile):
    if (window.thread_id and state.get("confirmed") is True and state.get("main") is False
            and profile.get("assistant") and "thread" not in state):
        state["thread"] = thread_receipt(state, profile, window.thread_id)


def saved_link(state, profile):
    if "thread" not in state:
        return None
    record = state["thread"]
    key = record.get("id") if isinstance(record, dict) else None
    if (not isinstance(key, str) or not muse_window.THREAD_ID.fullmatch(key)
            or not profile.get("assistant") or record != thread_receipt(state, profile, key)):
        raise sw.WindError("Cannot verify the saved Muse conversation for this account. "
                           "Check the assistant and the original chat in Muse.")
    return muse_window.THREAD_ROOT + key


def test_message(code):
    return (f"Second Wind connection check {code}. Do not use tools or take actions. "
            f"Reply with exactly OK {code}")


def prepare_prompt(text, mode, *, connection_test=False):
    tag = "second-wind " + secrets.token_hex(4)
    if connection_test:
        text = test_message(tag.split()[-1])
    restriction = ("Report only. Do not send, post, buy, delete, contact anyone or change anything.\n\n"
                   if mode == "review" else "\n")
    return tag, "[" + tag + "]\n" + restriction + text


def checked_reply(state, outcome, output, code, delivery):
    """Only a settled, exact response proves the live test. Hide unrelated text."""
    if not state or not state.get("connection_test"):
        return output, code, delivery
    if outcome != "settled" or code not in (0, 4):
        return "", code, delivery
    if not output and not state["open"]:
        return "", code, delivery
    expected = "OK " + state["tag"].split()[-1]
    if output.strip() == expected:
        return expected, 0, "Verified the matching reply in a new Muse side chat.\n"
    return "", 4, "Muse did not return the exact check ID. Inspect the original chat. Never resend automatically.\n"


def mark_read(state):
    if state["unread"]:
        state["last_digest"] = muse_window.fingerprint(state["unread"][-1])
        state["seen"] += len(state["unread"])
        state["unread"] = []


def sending_hint(state):
    if (state and state.get("confirmed") and state.get("open")
            and state.get("main") is False and not state.get("title")):
        return ('If Muse shows "Still sending", bring Muse to the front and leave the '
                'original chat open. ')
    return ""


def pending_hint(state, action):
    """Report the saved receipt without opening a chat or consuming a reply."""
    if state.get("retry_notice"):
        return WAITING["retry"].strip()
    if state.get("confirmed"):
        receipt = "Message visible in Muse. Reply pending."
    else:
        receipt = "Muse delivery is unconfirmed."
    return f"{receipt} {sending_hint(state)}Let any active caller finish, then run {action} if still pending. Never resend."


def doctor(args):
    """Check the host and the existing window without opening or changing a chat."""
    if sw.config_path().exists():
        cfg = sw.load_config()
        if args.account or any(p.get("kind") == "muse" for p in cfg["accounts"].values()):
            cfg, profile = pick(args)
        else:
            profile = {}
    elif args.account:
        raise sw.WindError("no Muse account is configured yet")
    else:
        profile = {}
    if profile:
        path = state_path(profile)
        state = read_state(path) if path.exists() else {}
        if state.get("open") or state.get("unread"):
            hint = pending_hint(state, sw.remote_action(cfg, profile, "check"))
            print(f"PENDING  [{state['tag']}] {hint}")
            return 3
    try:
        screen = inspect_window(profile)
    except sw.DeliveryBlocked as exc:
        print("BLOCKED  " + str(exc))
        return 3
    except muse_window.MuseError as exc:
        print("BLOCKED  " + str(exc))
        print("For a manual handoff, use muse draft --prompt-file PATH. This sends nothing.")
        return 3
    if not profile:
        print("AVAILABLE  Muse chat is visible. Use muse setup --assistant NAME to pin it.")
    else:
        chat = "main chat" if profile.get("default_chat") == "main" else "new side chat"
        print(f"READY  Muse chat and assistant matched. Default destination: {chat}." if profile.get("assistant") else
              "AUTH  Muse chat is visible. No assistant name is pinned.")
    if screen.route:
        label = {"main": "Main chat", "new": "new side chat", "thread": "existing side chat"}[screen.route]
        print("Visible now: " + label + ".")
    return 0


def status_of(profile):
    return {"email": profile.get("assistant") or "not pinned", "authMethod": "Muse app window",
            "subscriptionType": "Muse"}


def finish(config, profile, path, workspace, mode, prompt, output, code, started, diagnostics, delivery,
           result=""):
    sw.record_exchange(path, name=profile["_role"], profile=profile, status=status_of(profile),
                       workspace=workspace, mode=mode, command=["muse", "window"], prompt=prompt,
                       output=output, returncode=code, elapsed=time.monotonic() - started,
                       diagnostics=diagnostics + delivery, config=config, delivery=result)
    if output:
        print(output)
    if diagnostics:
        print(diagnostics.rstrip(), file=sys.stderr)
    print(f"second-wind: exchange {path}", file=sys.stderr)


class Signals:
    """SIGTERM reads as an interrupt while the exchange runs, and both are
    held off while the record is written."""

    def __enter__(self):
        self.previous = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)

        def interrupted(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
        return self

    def hold(self):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)

    def __exit__(self, *exc):
        signal.signal(signal.SIGINT, self.previous[0])
        signal.signal(signal.SIGTERM, self.previous[1])


def run(args, config, profile, *, connection_test=False):
    phase, interrupted, outcome = "before", False, "waiting"
    window = state = path = None
    diagnostics, texts = "", []
    with Signals() as signals:
        try:
            if args.model or args.effort or args.bot:
                raise sw.WindError("Muse does not support --model, --effort or --bot")
            workspace = Path(args.workspace).expanduser().resolve()
            if not workspace.is_dir():
                raise sw.WindError("workspace is not a directory")
            prompt = "" if connection_test else sw.read_prompt(args.prompt_file)
            timeout = args.timeout
            if timeout is None:
                timeout = muse_window.SIDEBAR_SECONDS + 30 if connection_test else int(config.get("timeout_seconds", 7200))
            if timeout <= 0:
                raise sw.WindError("timeout must be a positive number of seconds")
            mode = "work" if args.work else "review"
            # The tag is how the message is found again on the screen, by this
            # run and by a later check.
            tag, prompt = prepare_prompt(prompt, mode, connection_test=connection_test)
            if mode == "review":
                diagnostics = "Review restriction is an instruction only, not enforced on the assistant.\n"
            spot = state_path(profile)
            if spot.exists():
                previous = read_state(spot)
                if previous.get("unread"):
                    raise sw.WindError("unread replies from the last run; run check first")
                if previous.get("open"):
                    raise sw.WindError("an earlier message has not been collected; run check first")
            started = time.monotonic()
            record = sw.exchange_path(config, args.account, workspace)
            record.touch(mode=0o600, exist_ok=False)
            path = record
            state = {"tag": tag, "title": "", "main": bool(args.main_chat), "seen": 0,
                     "workspace": str(workspace), "mode": mode, "unread": [], "open": False, "confirmed": False}
            if connection_test:
                state["connection_test"] = True
            window = open_window(profile)
            window.deadline = window.clock() + timeout

            def sending():
                nonlocal phase
                # Recorded before Send is pressed: a failed save must still
                # read as nothing sent.
                state["open"] = True
                sw.save_grokbot_state(spot, state)
                phase = "sending"

            initial = window.send(prompt, tag, main=state["main"], sending=sending)
            phase = "after"
            state.update(title=window.title, saw_busy=window.saw_busy, confirmed=True, unread=initial or [],
                         retry_notice=window.retry_seen)
            sw.save_grokbot_state(spot, state)

            def checkpoint(fresh):
                if fresh != state["unread"] or window.title != state["title"]:
                    state.update(unread=list(fresh), title=window.title)
                    sw.save_grokbot_state(spot, state)

            if window.retry_seen:
                outcome = "retry"
            elif args.detach:
                outcome = "detached"
            else:
                if connection_test and args.timeout is None:
                    # Leave the time allowed for a test reply unchanged.
                    window.deadline = window.until(30)
                texts, outcome = window.collect(tag, 0, window.deadline, checkpoint, minimum=len(state["unread"]))
                if outcome == "settled":
                    remember_thread(window, state, profile)
                state["retry_notice"] = outcome == "retry"
        except muse_window.NotSent as exc:
            if phase == "sending":
                # The last verification failed after writing the recovery
                # marker but before pressing Send.
                phase = "before"
            diagnostics += str(exc) + "\n"
        except KeyboardInterrupt:
            interrupted = True
            diagnostics += "Interrupted.\n"
        except Exception as exc:
            diagnostics += str(exc) + "\n"
            outcome = "waiting"
        signals.hold()
        if state and not args.detach:
            texts = list(state["unread"]) or texts
        output = "\n\n".join(texts)
        if phase == "before":
            code, delivery = (130 if interrupted else 2), "Nothing sent.\n"
        elif phase == "sending":
            code, delivery = (130 if interrupted else 124), ("The message may have been delivered. "
                                                             "Collect with check; never resend.\n")
        elif interrupted:
            code, delivery = 130, WAITING["waiting"]
        elif outcome == "detached":
            code, delivery = 0, (f"Message visible [{tag}]. Reply pending. Run {sw.remote_action(config, profile, 'check')}. "
                                 "Never resend.\n")
        elif outcome == "settled" and output.strip():
            code, delivery = 0, ""
        elif outcome == "settled":
            code, delivery = 4, "The assistant finished without replying. Never resend.\n"
        else:
            code, delivery = 124, WAITING[outcome]
        if phase == "after" and outcome == "waiting" and not interrupted:
            delivery = sending_hint(state) + delivery
        output, code, delivery = checked_reply(state, outcome, output, code, delivery)
        result = ("unsent" if phase == "before" else "uncertain" if phase == "sending" else
                  "complete" if outcome == "settled" else "pending")
        try:
            if window is not None:
                if result in ("pending", "uncertain") and not window.title and not state["main"]:
                    window.leave_open = True
                try:
                    window.restore()
                except Exception:
                    pass
            if path is not None:
                finish(config, profile, path, workspace, mode, prompt, output, code, started, diagnostics, delivery,
                       result)
                if state and state["open"]:
                    if window and window.title:
                        state["title"] = window.title
                    state["saw_busy"] = window.saw_busy
                    if not interrupted and not args.detach and (not connection_test or outcome == "settled"):
                        mark_read(state)
                    if result in ("complete", "unsent"):
                        state["open"] = False
                    sw.save_grokbot_state(spot, state)
            elif diagnostics:
                print(diagnostics.rstrip(), file=sys.stderr)
        except (Exception, KeyboardInterrupt) as exc:
            print(str(exc), file=sys.stderr)
            if phase == "sending":
                code, delivery = 124, "Delivery uncertain. Collect with check. Never resend.\n"
            elif phase == "after":
                code, delivery = 124, WAITING["waiting"]
        print(delivery, file=sys.stderr, end="")
        return code


def pick(args):
    config = sw.load_config()
    name = args.account
    if not name:
        names = [name for name, value in config["accounts"].items() if value.get("kind") == "muse"]
        if len(names) != 1:
            raise sw.WindError("specify a Muse account; choose one of: " + ", ".join(names))
        name = names[0]
    profile = sw.account(config, name)
    if profile.get("kind") != "muse":
        raise sw.WindError("account is not a Muse account")
    return config, profile


def check(args):
    started = time.monotonic()
    config, profile = pick(args)
    if not math.isfinite(args.wait) or args.wait < 0:
        raise sw.WindError("wait must be a finite non-negative number")
    spot = state_path(profile)
    if not spot.exists():
        raise sw.WindError("nothing has been sent from this account; use read for the recent conversation")
    state = read_state(spot)
    expected_link = saved_link(state, profile)
    window, outcome, diagnostics, interrupted = None, "error", "", False
    with Signals() as signals:
        try:
            window = open_window(profile)
            window.saw_busy = bool(state.get("saw_busy"))
            window.open_job(state["title"], state["tag"], main=state.get("main", False))
            state["confirmed"] = True
            seen = state["seen"]

            def checkpoint(fresh):
                # Preserve any durable replies if a partially drawn chat
                # temporarily shows fewer bubbles than the last snapshot.
                if window.reply_start + len(fresh) < state["seen"] + len(state["unread"]):
                    return
                if fresh != state["unread"] or (window.title and window.title != state["title"]):
                    state.update(unread=list(fresh), seen=window.reply_start, title=window.title or state["title"])
                    sw.save_grokbot_state(spot, state)

            # A job that already ended is only looked at; one still open is
            # given time to start.
            _, outcome = window.collect(state["tag"], seen, window.clock() + args.wait, checkpoint,
                                        patience=45 if state.get("open") else 0, last_digest=state.get("last_digest"),
                                        minimum=seen + len(state["unread"]), expected_link=expected_link)
        except KeyboardInterrupt:
            interrupted, diagnostics = True, "Interrupted.\n"
        except Exception as exc:
            diagnostics = str(exc) + "\n"
        signals.hold()
        # The saved replies belong to the earlier assistant. If the identity
        # or chat cannot be verified, leave them private and recoverable.
        output = "\n\n".join(state["unread"]) if outcome != "error" and not interrupted else ""
        previous = ("the earlier message was visible in Muse" if state.get("confirmed") else "delivery still unconfirmed")
        if interrupted:
            code, delivery = 130, previous + ". Check again. Never resend.\n"
        elif outcome == "settled":
            code, delivery = 0, "" if output else "no new replies; the assistant is idle\n"
        elif outcome == "error":
            code, delivery = 124, previous + ". Check again. Never resend.\n"
        elif outcome == "waiting":
            code = 124
            delivery = sending_hint(state) + ("More may follow. Check again. Never resend.\n" if output else
                                              "Still working. Check again later. Never resend.\n")
        else:
            code, delivery = 124, WAITING[outcome]
        output, code, delivery = checked_reply(state, outcome, output, code, delivery)
        try:
            if window is not None:
                try:
                    window.restore()
                except Exception:
                    pass
            if output or outcome == "error" or (state.get("connection_test") and code == 4):
                workspace = Path(state["workspace"])
                path = sw.exchange_path(config, profile["_role"], workspace)
                finish(config, profile, path, workspace, state.get("mode", "review"),
                       "Collect replies to the last message; no message sent.", output, code, started,
                       diagnostics, delivery, "complete" if outcome == "settled" else
                       "pending" if state.get("confirmed") else "uncertain")
            elif diagnostics:
                print(diagnostics.rstrip(), file=sys.stderr)
            if not interrupted and outcome != "error":
                if not state.get("connection_test") or outcome == "settled":
                    mark_read(state)
                state["retry_notice"] = outcome == "retry"
                if window:
                    state["saw_busy"] = window.saw_busy
                if outcome == "settled":
                    remember_thread(window, state, profile)
                    state["open"] = False
                sw.save_grokbot_state(spot, state)
        except (Exception, KeyboardInterrupt) as exc:
            print(str(exc), file=sys.stderr)
            code, delivery = 124, previous + ". Check again. Never resend.\n"
        print(delivery, end="", file=sys.stderr if code or output else sys.stdout)
        return code


def setup(args):
    name = args.account or "muse"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise sw.WindError("invalid account name")
    profile = {"kind": "muse", "label": args.label or "Muse"}
    if args.assistant:
        profile["assistant"] = args.assistant.strip()
    previous = sw.config_path().read_bytes() if sw.config_path().exists() else None
    data = json.loads(previous) if previous is not None else {"version": 4, "accounts": {}}
    sw.normalise_config(data)
    if name in data.get("aliases", {}) or (name in data and name != "accounts"):
        raise sw.WindError("account name conflicts with an existing role or alias")
    existing = data.setdefault("accounts", {}).get(name)
    if existing and existing.get("kind") != "muse":
        raise sw.WindError("account name belongs to another client kind")
    if existing:
        # A display-name update must not discard other per-profile settings.
        profile = dict(existing, **profile)
        if not args.label:
            profile["label"] = existing["label"]
    if args.default_chat:
        profile["default_chat"] = args.default_chat
    elif existing and existing.get("assistant") != profile.get("assistant"):
        # An opt-in to use the main conversation belongs to one assistant.
        profile.pop("default_chat", None)
    if existing:
        path = state_path({"_role": name})
        if path.exists() and (existing.get("assistant") != profile.get("assistant")
                              or existing.get("default_chat", "side") != profile.get("default_chat", "side")):
            state = read_state(path)
            if state.get("open") or state.get("unread"):
                raise sw.WindError("collect the pending Muse task before changing assistant or default chat")
    data["accounts"][name] = profile
    checked = sw.account(sw.normalise_config(data), name)
    # Proved against the window before anything is written.
    identity(checked)
    sw.save_setup(data, previous)
    print("Muse account configured: " + name)
    return 0


def connection_check(args):
    """Preview offline, or run one fixed review through the normal Muse safeguards."""
    config, profile = pick(args)
    if not profile.get("assistant"):
        raise sw.WindError("pin the assistant name with muse setup --assistant NAME before testing")
    if not args.send:
        path = state_path(profile)
        saved = read_state(path) if path.exists() else {}
        if saved.get("open") or saved.get("unread"):
            print(pending_hint(saved, sw.remote_action(config, profile, "check")))
            return 3
        print(f"Preview  {profile['_role']} · {profile['assistant']} · new side chat · review")
        print(test_message("<random ID>"))
        print("Nothing sent. After checking the assistant, use "
              + sw.remote_action(config, profile, "test") + " --send for one live test. It uses Muse allowance.")
        return 0
    if args.wait is not None and (not math.isfinite(args.wait) or args.wait <= 0):
        raise sw.WindError("the live test needs a finite, positive --wait in seconds")
    request = SimpleNamespace(account=profile["_role"], main_chat=False, work=False, detach=False,
                              timeout=args.wait, model=None, effort=None, bot=None, workspace=".")
    with sw.conversation_lock("muse-window", "Muse"):
        return run(request, config, profile, connection_test=True)


def command(args):
    try:
        if args.action == "check" and args.wait is None:
            args.wait = 30
        if args.send and args.action != "test":
            raise sw.WindError("--send is only for muse test")
        if args.saved and args.action != "link":
            raise sw.WindError("--saved is only for muse link")
        if args.action != "setup" and (args.assistant is not None or args.label is not None):
            raise sw.WindError("--assistant and --label are only for muse setup")
        args.account = sw.assistant_account(args)
        if args.default_chat and args.action != "setup":
            raise sw.WindError("--default-chat is only for muse setup")
        if args.action == "draft":
            _, prompt = prepare_prompt(sw.read_prompt(args.prompt_file), "review")
            print(prompt.rstrip("\n"))
            print("Manual Muse review. Paste into a new side chat. Nothing sent or tracked.", file=sys.stderr)
            return 0
        if args.prompt_file:
            raise sw.WindError("Only muse draft takes --prompt-file.")
        if args.action == "doctor":
            return doctor(args)
        if args.action == "test":
            return connection_check(args)
        with sw.conversation_lock("muse-window", "Muse"):
            return _command(args)
    except muse_window.MuseError as exc:
        raise sw.WindError(str(exc)) from None


def _command(args):
    if args.action == "setup":
        return setup(args)
    if args.action == "check":
        return check(args)
    config, profile = pick(args)
    if args.action == "link":
        spot = state_path(profile)
        if not spot.exists():
            raise sw.WindError("No tracked Muse conversation for this account.")
        state = read_state(spot)
        if state.get("main") is not False:
            raise sw.WindError("Only a tracked side chat has its own Muse link.")
        if state.get("confirmed") is not True:
            raise sw.WindError("Delivery is unconfirmed. Use " + sw.remote_action(config, profile, "check")
                               + " to locate the message. Do not resend.")
        if not profile.get("assistant"):
            raise sw.WindError("Set the assistant name with muse setup before looking up a link.")
        link = saved_link(state, profile)
        if args.saved:
            if not link or state["open"] or state["unread"]:
                raise sw.WindError("No saved link for a settled side chat. Check the original conversation in Muse.")
            print(link)
            return 0
        window = open_window(profile)
        if link:
            # Verify the current assistant without searching, changing chats
            # or recording any new activity against the original message.
            screen = window.ready(muse_window.MuseError, retry_interrupted=True)
            window.safe_to_act(screen)
            if (screen.thread_url != link and
                    muse_window.replies_after(screen.messages, state["tag"]) is not None):
                raise sw.WindError("The visible conversation differs from the saved Muse link.")
            print(link)
            return 0
        try:
            link = window.job_link(state["title"], state["tag"])
        finally:
            window.restore(allow_busy=False)
        print(link)
        return 0
    if args.action == "drop":
        # For a job that will never settle, such as one left at an approval
        # card. Nothing is sent or pressed; the chat stays in Muse.
        spot = state_path(profile)
        if spot.exists():
            state = read_state(spot)
            if state["unread"]:
                raise sw.WindError("collect unread replies with check before closing the local job")
            state["open"] = False
            sw.save_grokbot_state(spot, state)
        print("the last job is closed here; anything the assistant says later stays in Muse")
        return 0
    window = open_window(profile)
    if args.action == "screen":
        window.backend.prepare()
        print(muse_window.tree_to_text(window.backend.tree(), redact=True), end="")
        return 0
    if args.last <= 0:
        raise sw.WindError("last must be positive")
    screen = window.ready(sw.WindError)
    where = "side chat: " + screen.chat if screen.chat else "main chat, or a side chat with no name yet"
    print("Muse is showing the " + where, file=sys.stderr)
    for who, text in screen.messages[-args.last:]:
        print(("assistant: " if who == "assistant" else "user: ") + text + "\n")
    return 0


def add_parser(commands):
    muse = commands.add_parser("muse", help="talk to the assistant in the Muse desktop app", allow_abbrev=False)
    muse.add_argument("account", nargs="?")
    muse.add_argument("action", choices=("doctor", "test", "draft", "read", "check", "link", "drop", "screen", "setup"),
                      help="link prints the private URL of the last verified side chat")
    muse.add_argument("--send", action="store_true",
                      help="test only. Send one connection check in a new side chat. Without this flag test previews.")
    muse.add_argument("--saved", action="store_true",
                      help="link only. Print the last settled side chat's private address from its receipt "
                           "without opening Muse or checking the current sign-in.")
    muse.add_argument("--prompt-file", help="draft: print a review prompt locally from a file or - for stdin")
    muse.add_argument("--last", type=int, default=10)
    muse.add_argument("--wait", type=float,
                      help="seconds for check or total time for test --send. The default allows 30 seconds "
                           f"for replies plus up to {muse_window.SIDEBAR_SECONDS} for test startup.")
    muse.add_argument("--account", action="append", dest="account_options", metavar="NAME")
    muse.add_argument("--assistant", help="the assistant's name as the app shows it; pins the account to it")
    muse.add_argument("--default-chat", choices=("side", "main"),
                      help="setup only. Save a preferred destination for this assistant. New profiles use side.")
    muse.add_argument("--label")
    muse.set_defaults(handler=command)
