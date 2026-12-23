"""Read-only preflight for a manual Grok Bot handoff on macOS.

The app exposes the current chat, its composer and alerts as separate
Accessibility regions. A visible bot name cannot identify its human owner
or prove the legacy API works. Never navigate, type or press a control here.
"""

from __future__ import annotations

import re
import time

from muse_window import Mac, MuseError, blocking_dialog


BUNDLE = "com.anysphere.sand"
SKIP = ("AXApplicationLog", "AXLandmarkComplementary")
RESET = re.compile(
    r"^Resets ((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), "
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
    r"(?:[1-9]|[12][0-9]|3[01]) at (?:[1-9]|1[0-2]):[0-5][0-9] [AP]M)\."
)


def _only(nodes):
    return nodes[0] if len(nodes) == 1 else None


def _composer_alerts(main, form):
    """Read notices beside the form or its wrappers, never chat or draft text."""
    parents = {child: node for node in main.walk() for child in node.children}
    group = parents.get(form)
    if group is main:
        return None
    alerts = []
    while group is not main:
        # The app can put the log and the composer inside a shared container.
        # Follow only the ancestor chain of the verified message box.
        if not group or group.role != "AXGroup" or group.sub:
            return None
        alerts.extend(n for n in group.children if n.sub in ("AXApplicationStatus", "AXApplicationAlert"))
        group = parents.get(group)
    return alerts


def inspect_chat(root, expected):
    """Name only fixed UI states and a strictly parsed reset time."""
    def missing(part):
        return "BLOCKED", "Show one Grok Bot chat. Could not verify " + part + "."

    nodes = list(root.walk())
    if any(blocking_dialog(root, n) for n in nodes):
        return "BLOCKED", "Close the dialog in Grok Bot and check again."
    web = _only([n for n in nodes if n.role == "AXWebArea"])
    if not web or web.label != "Grok Bot":
        return missing("a single app window")
    if any(n.role in ("AXMenu", "AXMenuItem") for n in web.walk()):
        return "BLOCKED", "Close the menu in Grok Bot and check again."
    main = _only([n for n in web.walk() if n.sub == "AXLandmarkMain"])
    if not main:
        return missing("the main chat")
    header = _only([n for n in main.children if n.sub == "AXSectionHeader"])
    if not header:
        return missing("the chat header")
    heading = _only([n for n in header.walk() if n.role == "AXHeading"])
    if not heading or not expected or heading.label != expected or main.label != expected:
        return "BLOCKED", "The selected chat did not match the requested bot. Open it in Grok Bot."
    button = _only([n for n in heading.walk() if n.role == "AXButton"
                    and n.label == "View conversation details"])
    if not button or [n.value for n in button.walk() if n.role == "AXStaticText"] != [expected]:
        return missing("the conversation details button")
    if not _only([n for n in main.walk() if n.sub == "AXApplicationLog"]):
        return missing("the conversation log")
    form = _only([n for n in main.walk() if n.sub == "AXLandmarkForm"])
    if not form:
        return missing("one composer")
    box = _only([n for n in main.walk() if n.role == "AXTextArea"])
    if not box or box not in form.walk() or box.label != "Prompt" or not any(
            n.role == "AXPopUpButton" and n.label == "Composer actions" for n in form.walk()):
        return missing("the prompt and its controls")
    alerts = _composer_alerts(main, form)
    if alerts is None:
        return missing("the composer area")
    draft = box.value not in ("", "\n")
    for alert in alerts:
        if alert.label == "Weekly usage limit reached":
            message = "Grok Bot weekly usage limit reached."
            dates = {m[1] for n in alert.children if n.role == "AXStaticText"
                     for m in [RESET.match(n.value)] if m}
            if len(dates) == 1:
                message += " Resets " + dates.pop() + " (app time)."
            if any(n.role == "AXButton" and n.label in ("Use Reset", "Use reset") for n in alert.walk()):
                message += " The app offers a usage reset. Only the account owner should decide whether to use it."
            return "LIMIT", message + (" Draft protected." if draft else "")
    if draft:
        return "BLOCKED", "The bot name matched. Draft protected. Finish it in Grok Bot first."
    if (alerts or any(n.role == "AXButton" and n.label in ("Allow", "Approve", "Deny", "Stop", "Cancel")
                      for n in main.walk()) or not any(
            n.role == "AXButton" and n.label == "Start voice chat" for n in form.walk())):
        return "BLOCKED", "Check the notice or active task beside the Grok Bot message box."
    return "VISIBLE", "Bot name matched. Empty composer. Check the account before a manual handoff."


def doctor(expected):
    backend = Mac(BUNDLE)
    try:
        backend.prepare(launch=False)
        # Electron's documented accessibility switch is local to this app.
        # It cannot grant the macOS permission for the calling process.
        if not backend.enable_electron_tree():
            print("BLOCKED  Grok Bot did not expose its accessibility controls.")
            return 3
        root = backend.tree(skip_contents=SKIP)
        if not any(n.role == "AXWebArea" for n in root.walk()):
            time.sleep(0.4)
            root = backend.tree(skip_contents=SKIP)
        state, detail = inspect_chat(root, expected)
    except MuseError as exc:
        print("BLOCKED  " + str(exc).replace("Muse", "Grok Bot"))
        return 3
    print(state + "  " + detail + " Desktop only. No message sent.")
    return 0 if state == "VISIBLE" else 3
