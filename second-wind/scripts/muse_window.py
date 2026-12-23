#!/usr/bin/env python3
"""Talk to the Muse desktop app through its own window.

Muse has no command-line client and no key of the user's own to call it with,
so this reads and operates the official app through the macOS Accessibility
interface, the one a screen reader uses. Nothing is typed, the clipboard is
not touched and the app is never brought to the front. Every action names the
control it acts on, and that control is found by its label on the screen as
it is at that moment; a screen that is not the chat is reported, not guessed
at. No session cookie or token is read.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import re
import subprocess
import sys
import time


BUNDLE = "com.meta.endo"
THREAD_ROOT = "https://muse.ai/thread/"
THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Controls the app draws round a message. They are not part of what was said.
CHROME = frozenset(("React", "Reply", "More options", "Copy response", "Copy code", "Download code", "Try again"))
# The assistant asking the person for permission: a Deny beside one of these.
# It has been a card in the chat and a panel beside it, with different words.
ALLOW = frozenset(("Allow", "Allow once", "Allow for this task", "Always allow"))
QUIET_SECONDS = 8
# Muse 20 can take over a minute to populate Side chats after a cold
# start. Only its explicit loading indicator warrants the extra time.
SIDEBAR_SECONDS = 150
# The app's own words for its controls. Any other label was written by the
# person or the assistant, and is left out of a report.
KNOWN = CHROME | frozenset((
    "Muse", "Chat", "Search", "Settings", "Side chats", "New side chat", "Main chat", "Channels", "Chat thread",
    "Chat messages", "Message", "Send", "Stop", "Attach file", "Feed", "Ideas", "Goals", "Library",
    "Create a space", "Side chat options", "Loading side chats", "Resize panel", "Invite", "Dictate a message", "Call your assistant",
    "Allow", "Allow for this task", "Always allow", "Deny", "Close panel"))
# Muse can append the age and actions as the row gains focus. Match only
# complete suffixes, never an arbitrary continuation of the chat name.
NOTES = re.compile(r"(?: Unread updates)?(?: just now| \d+ ?[a-z]{1,3})?(?: More thread actions)?")
DIALOGS = frozenset(("AXApplicationDialog", "AXApplicationAlertDialog", "AXDialog", "AXSystemDialog"))
SILENT = frozenset(("AXListMarker", "AXButton", "AXPopUpButton", "AXSlider", "AXImage"))
IN_USE_SECONDS = 15
# An AX deadline on the application object does not apply to child elements.
# Bound both each message and the whole snapshot, including the fallback.
AX_MESSAGE_SECONDS = 2.0
AX_SNAPSHOT_SECONDS = 8.0
AX_READ_FAILURES = {
    -25202: "Muse changed its window during the read. Check the visible chat.",
    -25204: "Muse stopped responding during the read. Check the visible chat.",
    -25211: "Accessibility became unavailable. Check the permission for the calling app.",
}


class MuseError(RuntimeError):
    """Something stopped the exchange. The message says what, in plain words."""


class NotSent(MuseError):
    """Raised only while it is certain that nothing has been sent."""


class Unrecognised(MuseError):
    """The window is showing something other than the chat."""


class Redraw(Unrecognised):
    """A control vanished mid-snapshot. Discard every reference from that read."""


class InterruptedRead(Unrecognised):
    """The app could not answer an Accessibility read in time."""


def _check_read(error):
    if error == -25202:  # kAXErrorInvalidUIElement during navigation or streaming
        raise Redraw(AX_READ_FAILURES[error])
    if error == -25204:  # kAXErrorCannotComplete
        raise InterruptedRead(AX_READ_FAILURES[error])
    if error in AX_READ_FAILURES:
        raise Unrecognised(AX_READ_FAILURES[error])


class Node:
    __slots__ = ("role", "sub", "desc", "title", "value", "url", "span", "children", "ref")

    def __init__(self, role="", sub="", desc="", title="", value="", url="", span="", ref=None):
        self.role, self.sub, self.desc, self.title = role, sub, desc, title
        self.value, self.url, self.ref = value, url, ref
        # Where a piece of text sits down the page: "top,bottom". Only the
        # order matters, to tell a new line from a change of style.
        try:
            top, bottom = span.split(",")
            self.span = (float(top), float(bottom))
        except ValueError:
            self.span = None
        self.children = []

    @property
    def label(self):
        return self.desc or self.title

    def walk(self):
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))


def _escape(text):
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("|", "\\p")


def _unescape(text):
    out, index = [], 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text):
            out.append({"n": "\n", "p": "|"}.get(text[index + 1], text[index + 1]))
            index += 2
        else:
            out.append(text[index])
            index += 1
    return "".join(out)


def tree_to_text(root, redact=False):
    """One line a node: indent, then role|subrole|description|title|value|url|span.

    With redact, nothing that was said or named by the person is printed: a
    value becomes its length, and so does any label that is not one of the
    app's own. That is the form to attach to a bug report.
    """
    lines = []

    def hide(label):
        if not label or label in KNOWN:
            return label
        if label.startswith("Message in "):
            return "Message in <%d>" % (len(label) - len("Message in "))
        return "<%d>" % len(label)

    def visit(node, depth):
        fields = [node.role, node.sub, node.desc, node.title, node.value, node.url,
                  "%g,%g" % node.span if node.span else ""]
        if redact:
            fields[4] = "<%d>" % len(node.value) if node.value else ""
            fields[5] = "<url>" if node.url else ""
            fields[2], fields[3] = hide(node.desc), hide(node.title)
        lines.append(" " * depth + "|".join(_escape(field) for field in fields).rstrip("|"))
        for child in node.children:
            visit(child, depth + 1)

    visit(root, 0)
    return "\n".join(lines) + "\n"


def tree_from_text(text):
    root, trail = None, []
    for line in text.splitlines():
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip(" "))
        fields = [_unescape(field) for field in line.strip(" ").split("|")]
        fields += [""] * (7 - len(fields))
        node = Node(*fields[:7])
        if root is None:
            root, trail = node, [node]
            continue
        del trail[max(depth, 1):]
        trail[-1].children.append(node)
        trail.append(node)
    if root is None:
        raise ValueError("empty tree")
    return root


def _named(label, name):
    """Whether a control in the side list is the one called name. The app adds
    notes after the name: unread updates, how old it is, more actions."""
    return label.startswith(name) and NOTES.fullmatch(label[len(name):]) is not None


def _join(pieces):
    """Text drawn as several pieces, back as it read. A piece that starts
    below the end of the one before it, with no space between them, began a
    new line; a piece beside it is only a change of style."""
    out, last = [], None
    for text, span in pieces:
        if (out and last and span and span[0] >= last[1] - 1 and out[-1][-1:].strip() and text[:1].strip()):
            out.append("\n")
        if text:
            out.append(text)
            last = span or last
    return "".join(out)


def _pieces(node, links=True):
    if node.role == "AXStaticText":
        return [(node.value, node.span)]
    if node.role == "AXLink":
        return [(_inline(node, links), node.span)]
    if node.role in SILENT:
        return []
    return [piece for child in node.children for piece in _pieces(child, links)]


def _inline(node, links=True):
    if node.role == "AXStaticText":
        return node.value
    if node.role == "AXLink":
        text = node.title or "".join(_inline(child, links) for child in node.children)
        if not links or not node.url or text.rstrip("/") == node.url.rstrip("/"):
            return text
        return "[%s](%s)" % (text, node.url)
    if node.role in SILENT:
        return ""
    return _join(_pieces(node, links))


def _list(node, lines, indent):
    for item in node.children:
        marker = next((child.value.strip() for child in item.children if child.role == "AXListMarker"), "")
        number = marker.rstrip(".)")
        text = "".join(_inline(child) for child in item.children if child.role not in ("AXList", "AXListMarker"))
        lines.append(indent + (number + ". " if number.isdigit() else "- ") + text.strip())
        for child in item.children:
            if child.role == "AXList":
                _list(child, lines, indent + "   ")


def _blocks(node, out, options):
    """The message as paragraphs, lists and code, in the order it was drawn."""
    run = []

    def flush():
        text = _join(run).strip()
        if text:
            out.append(text)
        del run[:]

    for child in node.children:
        role = child.role
        if role in ("AXStaticText", "AXLink"):
            run.extend(_pieces(child))
            continue
        flush()
        if role in ("AXButton", "AXPopUpButton"):
            if child.label and child.label not in CHROME:
                options.append(child.label)
        elif role == "AXList":
            lines = []
            _list(child, lines, "")
            out.append("\n".join(lines))
        elif child.sub == "AXPreformattedStyleGroup":
            out.append("```\n" + _inline(child).rstrip("\n") + "\n```")
        elif role == "AXHeading":
            out.append("## " + (_inline(child) or child.title).strip())
        elif role == "AXTable":
            rows = [row for row in child.walk() if row.role == "AXRow"]
            out.append("\n".join("| " + " | ".join(_inline(cell).strip() for cell in row.children) + " |"
                                 for row in rows))
        elif role == "AXImage":
            out.append("[image: %s]" % child.label if child.label else "[image]")
        elif role in SILENT:
            pass
        else:
            _blocks(child, out, options)
    flush()


def retry_for(messages, tags):
    """Associate a failed turn only with its preceding tagged user message."""
    if tags is None:
        return
    for who, text in reversed(messages):
        if who == "user":
            marker = re.match(r"\[(second-wind [a-f0-9]{8})\]", text.lstrip())
            if marker:
                tags.add(marker[1])
            return


def read_messages(log, retry_tags=None):
    """Who said what, oldest first, from the conversation as the app shows it.

    A message near the visible part is drawn in full, as nested groups. One far
    above it is a single line of text that begins "User message: " or
    "Assistant message: ". A line of text on its own is a time or a notice.
    """
    result = []
    for group in log.children:
        controls = {n.label for n in group.walk() if n.role in ("AXButton", "AXPopUpButton")}
        if "Deny" in controls and controls & ALLOW:
            # A transient approval card disappears once answered. Counting
            # it as a message would hide the next real reply from `check`.
            continue
        direct = [child for child in group.children if child.role == "AXStaticText"]
        if direct:
            first = direct[0].value
            if first.strip() == "You:":
                rest = group.children[group.children.index(direct[0]) + 1:]
                result.append(("user", _join([piece for child in rest
                                              for piece in _pieces(child, links=False)]).strip()))
            elif first.startswith("User message: "):
                result.append(("user", first[len("User message: "):].strip()))
            elif first.startswith("Assistant message: ") and "Try again" not in controls:
                result.append(("assistant", first[len("Assistant message: "):].strip()))
            if "Try again" in controls:
                retry_for(result, retry_tags)
            continue
        if "Try again" in controls:
            # A notice beside the app's retry action is not the answer.
            retry_for(result, retry_tags)
            continue
        if any(node.role == "AXSlider" for node in group.walk()):
            continue
        out, options = [], []
        _blocks(group, out, options)
        text = "\n\n".join(block for block in out if block.strip())
        if options:
            text += ("\n\n" if text else "") + "Options offered: " + " | ".join(options)
        if text:
            result.append(("assistant", text))
    return result


class Screen:
    def __init__(self):
        self.ok, self.reason = False, ""
        self.composer = self.send = self.new_side_chat = self.main_chat = None
        self.draft = self.chat = ""
        self.side_marker = False
        self.route = self.thread_url = ""
        self.busy = self.approval = False
        self.side_chats, self.messages, self.names = [], [], set()
        self.retry_tags = set()
        self.loading_chats = False
        self.search = self.clear_search = None
        self.searching = False
        self.results = []

    def row(self, name):
        """The side chat called name, in the side list."""
        # A second row can have the same title but a different unread badge.
        matches = [node for title, node in self.side_chats if _named(title, name)]
        return matches[0] if len(matches) == 1 else None


def assistant_names(outside, composer):
    """Use the chat header only. Never accept an identity from a message."""
    avatars = [node for node in outside
               if node.role == "AXImage" and node.label == "Muse avatar"]
    if not avatars:
        # Muse 17 and 18 put the name by the composer. Muse 20 can repeat
        # the same button twice. A toolbar or navigation label is no pin.
        for parent in outside:
            if composer not in parent.children:
                continue
            controls = parent.children[parent.children.index(composer) + 1:]
            names = {n.label for n in controls if n.role in ("AXButton", "AXImage")
                     and not (n.role == "AXImage" and n.label == "Agent avatar")
                     and n.label and (n.label == "Muse" or n.label not in KNOWN)}
            return names if len(names) == 1 else set()
        return set()
    if len(avatars) != 1:
        return set()
    # Muse 18.2 can put the name next to a generic portrait. Only trust the
    # first text of the adjacent two-line header, above this same composer.
    avatar = avatars[0]
    for parent in outside:
        siblings = parent.children
        if avatar not in siblings or composer not in siblings:
            continue
        start = siblings.index(avatar) + 1
        end = siblings.index(composer)
        for block in siblings[start:min(start + 4, end)]:
            if block not in outside or block.role != "AXGroup" or block.label:
                return set()
            if not block.children and block.sub == "AXEmptyGroup":
                continue
            if len(block.children) == 1 and block.children[0].role == "AXPopUpButton":
                continue
            if len(block.children) != 2 or any(n.role != "AXStaticText" or n.children
                                               for n in block.children):
                return set()
            name = block.children[0].value.strip()
            return {name} if name and "\n" not in name and len(name) <= 128 else set()
    return set()


def blocking_dialog(root, node):
    """The macOS sharing indicator is a sibling of the window being viewed.

    Identify only its exact single-control shell. It is never operated on.
    All sheets, nested dialogs and unfamiliar controls remain blockers.
    """
    if node.role == "AXSheet":
        return True
    if node.sub not in DIALOGS:
        return False
    if (root.role == "AXApplication" and node in root.children and node.role == "AXWindow"
            and node.sub == "AXDialog" and node.title == "Window" and not node.desc
            and not node.value and len(node.children) == 1
            and any(n.role == "AXWindow" and n.sub == "AXStandardWindow" for n in root.children)):
        button = node.children[0]
        if (button.role == "AXButton" and button.title == "WindowSharingSessionButton"
                and not (button.desc or button.sub or button.value or button.children)):
            return False
    return True


def read_screen(root, *, search_id=None):
    """Recognise the chat screen, or say why this is not it."""
    screen = Screen()
    nodes = list(root.walk())
    for node in nodes:
        if blocking_dialog(root, node):
            screen.reason = "a dialog is open in Muse. Close it before continuing."
            return screen
    pages = [node for node in nodes if node.role == "AXWebArea"]
    if not pages:
        screen.reason = "the Muse window shows no page; it may be closed, minimised or still loading"
        return screen
    if len(pages) != 1:
        screen.reason = "more than one page is open in Muse"
        return screen
    # Muse 20 exposes the current chat in the app's accessibility tree.
    # A blank composer alone also occurs on Main chat. Only retain a
    # canonical thread address, never a query, fragment or redirect.
    page = pages[0].url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if page == "https://muse.ai":
        screen.route = "main"
    elif page == "https://muse.ai/thread/new":
        screen.route = "new"
    elif page.startswith(THREAD_ROOT):
        screen.route = "thread"
        if THREAD_ID.fullmatch(page[len(THREAD_ROOT):]):
            screen.thread_url = page
    elif page.startswith(("http://", "https://")):
        screen.reason = "Muse is not showing a recognised chat page."
        return screen
    inside = list(pages[0].walk())
    logs = [n for n in inside if n.role == "AXGroup" and n.desc == "Chat messages"]
    navs = [n for n in inside if n.role == "AXGroup" and n.desc == "Side chats"]
    log = logs[0] if len(logs) == 1 else None
    nav = navs[0] if len(navs) == 1 else None
    held = set()
    for area in (log, nav):
        if area is not None:
            held.update(id(node) for node in area.walk())
    outside = [node for node in inside if id(node) not in held]
    composers = [node for node in outside if node.role == "AXTextArea" and
                 (node.label == "Message" or node.label.startswith("Message in "))]
    screen.composer = composers[0] if len(composers) == 1 else None
    new_chats = [n for n in nav.walk() if n.role == "AXButton" and n.label == "New side chat"] if nav else []
    screen.new_side_chat = new_chats[0] if len(new_chats) == 1 else None
    main_chats = []
    for node in nav.children if nav is not None else ():
        if node.role == "AXHeading":
            break
        if node.role == "AXButton" and _named(node.label, "Main chat"):
            main_chats.append(node)
    screen.main_chat = main_chats[0] if len(main_chats) == 1 else None
    asked = {node.label for node in inside if node.role in ("AXButton", "AXPopUpButton")}
    screen.approval = "Deny" in asked and bool(asked & ALLOW)
    # A search temporarily replaces the navigation buttons in Muse 20.
    # Never treat a user's existing search as our own or as a send target.
    if nav is not None:
        fields = [n for n in nav.children if n.role == "AXTextField" and n.sub == "AXSearchField"]
        clears = [n for n in nav.children if n.role == "AXButton" and n.label == "Clear search"]
        if nav.sub == "AXLandmarkNavigation" and len(fields) == 1 and fields[0].label == "Search":
            screen.search = fields[0]
        screen.searching = bool(clears or any(n.value for n in fields))
        if screen.searching:
            if (not search_id or not screen.search or screen.search.value != search_id
                    or len(clears) != 1 or main_chats or new_chats):
                screen.reason = "A side chat search is open in Muse. Clear it before continuing."
                return screen
            screen.clear_search = clears[0]
            screen.results = [n for n in nav.children if n.role == "AXButton" and n is not clears[0]]
    if (log is not None and screen.composer is not None and nav is not None
            and any(child.role == "AXGroup" and child.sub == "AXEmptyGroup"
                    and child.label == "Loading side chats" for child in nav.children)):
        # Cached messages and even controls can appear before the list is
        # usable. A loading screen can stop a handoff, never authorise one.
        screen.loading_chats = True
        screen.names = assistant_names(outside, screen.composer)
        screen.draft = screen.composer.value
        screen.reason = ("Muse is still loading side chats. Wait for the Main chat and New side chat "
                         "controls. If they stay missing, check the same assistant at https://muse.ai/ "
                         "with your existing account, then return to the app. Never resend a pending message.")
        return screen
    required = [("the conversation", log), ("the message box", screen.composer)]
    if not screen.searching:
        required.extend([("New side chat", screen.new_side_chat), ("Main chat", screen.main_chat)])
    missing = [name for name, found in required if found is None]
    if missing:
        # Unknown labels, including dialog titles, can contain names and file paths.
        screen.reason = "Muse is not showing the chat (no " + ", no ".join(missing) + ")."
        return screen
    screen.ok = True
    screen.draft = screen.composer.value
    label = screen.composer.label
    screen.chat = label[len("Message in "):] if label.startswith("Message in ") else ""
    screen.side_marker = screen.route in ("new", "thread") or any(
        n.role == "AXButton" and n.label == "Back to main chat" for n in outside)
    buttons = [node for node in outside if node.role == "AXButton"]
    sends = [node for node in buttons if node.label == "Send"]
    screen.send = sends[0] if len(sends) == 1 else None
    screen.busy = any(node.label == "Stop" for node in buttons)
    screen.names = assistant_names(outside, screen.composer)
    listed = False
    for node in nav.children:
        if node.role == "AXHeading":
            listed = node.title == "Side chats"
        elif listed and node.role == "AXButton" and node.title and node.label != "New side chat":
            screen.side_chats.append((node.title, node))
    screen.messages = read_messages(log, screen.retry_tags)
    if any(n.label == "Try again" for n in buttons):
        retry_for(screen.messages, screen.retry_tags)
    return screen


def replies_after(messages, tag):
    """What the assistant said after the message that carries tag, or None
    when that message is not on the screen."""
    replies = None
    for who, text in messages:
        if who == "user":
            if replies is not None:
                break  # a later human turn owns everything after it
            if text.lstrip().startswith("[" + tag + "]"):
                replies = []
        elif who == "assistant" and replies is not None:
            replies.append(text)
    return replies


def _same(left, right):
    return left.replace("\r\n", "\n").rstrip("\n") == right.replace("\r\n", "\n").rstrip("\n")


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Window:
    """The conversation, as a person at the window would work it."""

    def __init__(self, assistant=None, backend=None, sleep=time.sleep, clock=time.monotonic):
        self.assistant = assistant
        self.backend = backend or Mac()
        self.sleep, self.clock = sleep, clock
        self.saw_busy = False
        self.retry_seen = False
        self.title = ""
        self.origin = None
        self.tag = None
        self.thread_id = None
        self.leave_open = False
        self.deadline = None

    def until(self, seconds):
        end = self.clock() + seconds
        return min(end, self.deadline) if self.deadline is not None else end

    def before_action(self):
        if self.deadline is not None and self.clock() >= self.deadline:
            raise NotSent("the send deadline expired. Check the draft in Muse.")

    def screen(self, *, search_id=None, **read_options):
        return read_screen(self.backend.tree(**read_options), search_id=search_id)

    def wait(self, test, seconds, failure, error=MuseError):
        end = self.until(seconds)
        while True:
            screen = self.screen()
            if not screen.ok and screen.reason.startswith("a dialog is open"):
                raise Unrecognised("UNRECOGNISED SCREEN: " + screen.reason)
            if screen.approval:
                raise error("Muse is waiting for your approval. Allow or deny it in Muse first.")
            if screen.ok and test(screen):
                return screen
            if self.clock() >= end:
                raise error(failure + ("" if screen.ok else ": " + screen.reason))
            self.sleep(min(0.35, max(0, end - self.clock())))

    def safe_to_act(self, screen, draft="", allow_busy=False):
        if not screen.ok:
            raise Unrecognised("UNRECOGNISED SCREEN: " + screen.reason)
        if screen.approval:
            raise MuseError("Muse is waiting for your approval. Allow or deny it in Muse first.")
        if self.assistant and self.assistant not in screen.names:
            raise MuseError("Muse is not showing the assistant this account is set up for")
        if screen.busy and not allow_busy:
            raise MuseError("Muse is already working in this chat. Wait for it to finish.")
        if self.backend.in_use():
            raise MuseError("Muse is in use at the moment. Try again when it is free.")
        if not _same(screen.draft, draft) or (not draft and screen.draft):
            raise MuseError("the draft changed in Muse. It was left untouched.")

    def press(self, node, label):
        # The node comes from the screen just read, and is pressed only if it
        # is the control that was asked for.
        if node is None or not _named(node.label, label):
            raise MuseError("no " + label + " control on the screen")
        self.backend.press(node)

    def focused_field(self, screen, *, search=False):
        """Muse can apply an AXValue to whichever edit field has focus.
        Confirm both the field and its surrounding chat after any focus move."""
        field = screen.search if search else screen.composer
        if not self.backend.has_focus(field):
            self.before_action()
            self.backend.focus(field)
            self.sleep(0.35)
            current = self.screen()
            self.safe_to_act(current)
            if ((current.route, current.thread_url, current.chat, current.side_marker, current.messages) !=
                    (screen.route, screen.thread_url, screen.chat, screen.side_marker, screen.messages)):
                raise MuseError("Muse changed chats while focusing a field. Check the current chat.")
            screen = current
            field = screen.search if search else screen.composer
        other = screen.composer if search else screen.search
        if (field is None or field.value or not self.backend.has_focus(field)
                or (other and self.backend.has_focus(other))):
            raise MuseError("Cannot verify keyboard focus in Muse. No text was entered.")
        return screen

    def show(self, name, *, allow_busy=True):
        """Open the side chat called name; an empty name is the main chat.

        The main chat opens on a press. A side chat's row does not: it opens
        on Return while it holds the keyboard focus. So the row is given the
        focus, the screen is read again, and Return goes to Muse alone, and
        only if that row reports that it has the focus and the message box
        is empty.
        """
        screen = self.screen()
        self.safe_to_act(screen, allow_busy=allow_busy)
        if not name:
            self.press(screen.main_chat, "Main chat")
            return
        row = screen.row(name)
        if row is None:
            raise MuseError("that side chat is not in Muse's list")
        self.backend.focus(row)
        self.sleep(0.5)
        screen = self.screen()
        row = screen.row(name) if screen.ok else None
        self.safe_to_act(screen, allow_busy=allow_busy)
        if row is None or not self.backend.has_focus(row):
            raise MuseError("the side chat could not be selected in Muse's list")
        self.backend.press_return()

    def wait_for_sidebar(self, screen, end, error):
        """Wait only while Muse reports the list is loading. Never relaunch."""
        began, reported = self.clock(), False
        while screen.loading_chats or screen.ok:
            if screen.approval:
                raise error("Muse is waiting for your approval. Allow or deny it in Muse first.")
            if screen.draft:
                raise error("Muse has an unsent draft. It was left untouched.")
            if self.assistant and screen.names and self.assistant not in screen.names:
                raise error("Muse is not showing the assistant this account is set up for")
            if screen.ok:
                # The Mac could have locked during startup. Verify the
                # session and use only a fresh snapshot to continue.
                self.backend.prepare(launch=False)
                return self.screen()
            now = self.clock()
            if now >= end:
                break
            slow = now - began >= 8
            if slow and not reported and sys.stderr.isatty():
                print("second-wind: Muse is loading side chats. Waiting for the chat controls.", file=sys.stderr)
                reported = True
            self.sleep(min(3 if slow else 1, end - now))
            screen = self.screen()
        return screen

    def ready(self, error=NotSent, **read_options):
        """The chat screen, with the right assistant on it."""
        started = self.backend.prepare()
        sidebar_end = self.until(SIDEBAR_SECONDS)
        end = self.until(60 if started else 6)
        while True:
            root = self.backend.tree(**read_options)
            screen = read_screen(root)
            if screen.loading_chats:
                screen = self.wait_for_sidebar(screen, sidebar_end, error)
                break
            if not started and not any(node.role == "AXWindow" for node in root.children):
                # Running with its window closed: ask for the window again,
                # behind whatever is in front, and allow it time to load.
                self.backend.reopen()
                started, end = True, self.until(60)
            if screen.ok or screen.searching or self.clock() >= end or screen.reason.startswith("a dialog is open"):
                break
            self.sleep(min(1, max(0, end - self.clock())))
        if not screen.ok:
            raise Unrecognised("UNRECOGNISED SCREEN: " + screen.reason)
        if screen.approval:
            # Its panel covers the assistant's name, and nothing should be
            # started on top of a question to the person.
            raise error("Muse is waiting for your approval of a request; allow or deny it in Muse first")
        if self.assistant and self.assistant not in screen.names:
            raise error("Muse is not showing the assistant this account is set up for")
        return screen

    def free(self, seconds=60):
        """Wait for the person to stop using Muse, and for an empty message box.

        Changing the chat under someone who is typing would send their words to
        the wrong place, so a window in use is left alone.
        """
        # Check platform, permission and lock first. A locked Mac should
        # report that immediately, not after the foreground activity wait.
        screen = self.ready()
        end = self.until(seconds)
        waited = False
        while self.backend.in_use():
            if self.clock() >= end:
                raise NotSent("Muse is in use at the moment; try again when it is free")
            self.sleep(min(3, max(0, end - self.clock())))
            waited = True
        if waited:
            screen = self.ready()
        if screen.draft:
            raise NotSent("there is an unsent draft in Muse's message box; send or clear it first")
        return screen

    def empty_destination(self, main, *, require_route=False):
        """Allow time for Muse to restore a saved draft after changing chats."""
        previous, since = None, None

        def settled(screen):
            nonlocal previous, since
            wrong_route = (require_route or bool(screen.route)) and screen.route != ("main" if main else "new")
            if wrong_route or screen.chat or (screen.side_marker if main else screen.messages):
                previous, since = None, None
                return False
            if screen.draft:
                raise NotSent("Muse restored an unsent draft in that chat. It was left untouched.")
            self.safe_to_act(screen)
            now = self.clock()
            if previous != screen.messages or since is None:
                previous, since = screen.messages, now
                return False
            return now - since >= 0.8

        return self.wait(settled, 15, "the selected Muse chat did not settle with an empty message box",
                         error=NotSent)

    def send(self, text, tag, main=False, sending=lambda: None):
        """Put text in the message box of a new side chat and send it.

        sending is called once the message is in the box and checked, straight
        before Send is pressed. Up to that call nothing has been sent.
        """
        try:
            screen = self.free()
            self.safe_to_act(screen)
            self.before_action()
            # An untitled side chat cannot be restored by name. Do not
            # switch to Main chat in its place.
            self.origin = screen.chat or (None if screen.side_marker else "")
            self.tag = tag
            if main:
                # An untitled side chat has the same composer label as
                # Main chat. Explicitly select the unique navigation control.
                self.press(screen.main_chat, "Main chat")
            else:
                self.press(screen.new_side_chat, "New side chat")
            screen = self.empty_destination(main, require_route=bool(screen.route))
            screen = self.focused_field(screen)
            history = screen.messages
            destination = screen.side_marker, screen.route
            self.before_action()
            self.backend.set_value(screen.composer, text)
            screen = self.wait(lambda s: _same(s.draft, text) and s.send is not None, 10,
                               "the message could not be verified. Check the draft in Muse.")
            self.safe_to_act(screen, draft=text)
            if screen.chat or (screen.side_marker, screen.route) != destination or screen.messages != history:
                raise NotSent("the conversation changed before Send. Check the draft in Muse.")
            sending()
            # Saving the recovery record can take long enough for the draft,
            # assistant or active conversation to change. Discard stale AX refs.
            screen = self.screen()
            self.safe_to_act(screen, draft=text)
            if (screen.chat or (screen.side_marker, screen.route) != destination
                    or screen.messages != history or screen.send is None):
                raise NotSent("the conversation changed before Send. Check the draft in Muse.")
            self.before_action()
        except NotSent:
            raise
        except MuseError as exc:
            raise NotSent(str(exc)) from None
        self.press(screen.send, "Send")
        screen = self.wait(lambda s: replies_after(s.messages, tag) is not None and not _same(s.draft, text), 30,
                           "Send was pressed but the message has not appeared in the chat")
        if self.assistant and self.assistant not in screen.names:
            self.leave_open = True
            raise MuseError("The assistant changed during delivery. Check the tagged chat in Muse.")
        self.title = screen.chat
        self.saw_busy = screen.busy
        self.retry_seen = tag in screen.retry_tags
        if self.retry_seen:
            self.leave_open = True
        # A short reply can already be on screen in this first snapshot.
        # Save it before the next read or a detached return can lose it.
        return replies_after(screen.messages, tag) or []

    def find_repeated_title(self, start, title, tag, *, allow_busy):
        """Use only the generated ID in the sidebar. Never press a title
        chosen by position or take a reply or URL from a result snippet."""
        code = tag.split()[-1]
        origin = start.route, start.thread_url, start.chat

        def original(s):
            return s.thread_url and s.chat == title and replies_after(s.messages, tag) is not None

        def filtered(*, opened=False):
            screen = self.screen(search_id=code)
            self.safe_to_act(screen, allow_busy=opened and allow_busy and original(screen))
            if screen.clear_search is None:
                raise MuseError("The side chat search changed. Check the original message in Muse.")
            return screen

        def matches(row):
            # Muse shows the snippet above an age and the exact title.
            first, sep, last = row.title.partition("\n")
            return (not row.desc and not row.children and first.startswith("[" + tag + "] ") and bool(sep)
                    and re.fullmatch(r"(?:just now|\d+ ?[a-z]{1,3}) " + re.escape(title), last) is not None)

        self.safe_to_act(start)
        start = self.focused_field(start, search=True)
        if sum(_named(label, title) for label, _ in start.side_chats) < 2:
            raise MuseError("Muse changed its list of side chats. Check the original message.")
        self.backend.search_id(start.search, code)
        end, previous = self.until(8), None
        while True:
            screen = filtered()
            if (screen.route, screen.thread_url, screen.chat) != origin:
                raise MuseError("Muse changed chats during the search. Check the original message.")
            hits = [row for row in screen.results if matches(row)]
            if len(hits) > 1 or self.clock() >= end:
                self.press(screen.clear_search, "Clear search")
                raise MuseError("No unique tagged result. Open the original side chat in Muse and try again.")
            if hits and hits[0].title == previous:
                self.backend.press(hits[0])
                break
            previous = hits[0].title if hits else None
            self.sleep(0.35)

        end = self.until(8)
        while True:
            screen = filtered(opened=True)
            if original(screen):
                self.press(screen.clear_search, "Clear search")
                break
            if self.clock() >= end:
                raise MuseError("Cannot verify the original message. Inspect the side chat in Muse.")
            self.sleep(0.35)
        screen = self.wait(original, 5, "Show the original side chat in Muse and clear the search.")
        self.safe_to_act(screen, allow_busy=allow_busy)

    def open_job(self, title, tag, main=True, *, allow_busy=True):
        """Show the chat that holds the tagged message."""
        screen = self.ready(MuseError)
        if not allow_busy:
            self.safe_to_act(screen)
        self.tag = tag
        if replies_after(screen.messages, tag) is not None:
            self.origin = None
            return
        if not title and not main:
            raise MuseError("the side chat had no title yet. Open the tagged chat in Muse, then check again.")
        try:
            screen = self.free(20)
        except NotSent as exc:
            raise MuseError(str(exc)) from None
        self.origin = screen.chat or (None if screen.side_marker else "")
        if title and screen.row(title) is None:
            if (not main and self.assistant and screen.search and not screen.search.value
                    and (screen.route == "main" or screen.thread_url)
                    and re.fullmatch(r"second-wind [a-f0-9]{8}", tag)
                    and sum(_named(label, title) for label, _ in screen.side_chats) > 1):
                self.find_repeated_title(screen, title, tag, allow_busy=allow_busy)
                return
            raise MuseError("the side chat is missing or ambiguous. Open the chat with the original ID, then check again")
        self.show(title, allow_busy=allow_busy)
        self.wait(lambda s: replies_after(s.messages, tag) is not None, 15,
                  "the chat for the last job did not open; open it in Muse, then check again")

    def job_link(self, title, tag):
        """Return the app's own link only while it shows the tagged user turn.

        A chat title can change or be reused. Navigation can also update
        the address before the message list has finished redrawing.
        """
        self.open_job(title, tag, main=False, allow_busy=False)

        def verified_url():
            screen = self.screen()
            self.safe_to_act(screen)
            if not screen.thread_url or replies_after(screen.messages, tag) is None:
                raise MuseError("Cannot verify a link. Show the original tagged side chat in Muse and try again.")
            return screen.thread_url

        link = verified_url()
        self.sleep(0.35)
        if link != verified_url():
            raise MuseError("The Muse conversation changed. Check the side chat and try again.")
        return link

    def collect(self, tag, seen, deadline, checkpoint=lambda texts: None, patience=45,
                last_digest=None, minimum=0, expected_link=None):
        """Wait for the reply. Returns (new texts, state): settled, waiting,
        retry, approval or moved. Texts already returned (seen) are not repeated.
        An open job with no sign of activity is still pending. A check of an
        already closed job (patience=0) may return immediately."""
        previous, fresh, started = None, [], self.clock()
        self.thread_id = None
        previous_url, observed = None, started
        longest = max(seen, minimum)
        self.reply_start = seen
        was_busy = self.saw_busy
        changed = started
        while True:
            screen = self.screen()
            if not screen.ok:
                raise Unrecognised("UNRECOGNISED SCREEN: " + screen.reason)
            if screen.approval:
                self.leave_open = True
                return fresh, "approval"
            if self.assistant and self.assistant not in screen.names:
                self.leave_open = True
                raise MuseError("Muse is no longer showing the expected assistant. Check the chat in Muse.")
            mine = replies_after(screen.messages, tag)
            if expected_link and mine is not None and screen.thread_url != expected_link:
                self.leave_open = True
                raise MuseError("Cannot verify the saved Muse conversation. Open the original side chat.")
            if tag in screen.retry_tags:
                self.leave_open = True
                return fresh, "retry"
            if mine is not None and len(mine) < longest:
                # During a redraw the tag can survive while reply nodes vanish.
                # Keep the durable checkpoint. A partial view cannot prove idle.
                now = self.clock()
                if now >= deadline:
                    return fresh, "waiting"
                changed, previous = now, None
                self.sleep(min(2, deadline - now))
                continue
            if mine is not None:
                longest = len(mine)
                if screen.chat:
                    self.title = screen.chat
                # A timeout can fall halfway through a single streaming
                # bubble. Its completed text replaces the earlier partial.
                if seen and last_digest and len(mine) >= seen and fingerprint(mine[seen - 1]) != last_digest:
                    self.reply_start = seen - 1
                fresh = mine[self.reply_start:]
                checkpoint(fresh)
            if mine is None:
                self.leave_open = True
                return fresh, "moved"
            now = self.clock()
            if not patience and not screen.busy and not fresh and previous is None:
                return [], "settled"
            if screen.busy or was_busy or mine != previous:
                changed = now
                self.saw_busy = self.saw_busy or screen.busy
            # Settled is nothing running and nothing new for a while: the
            # assistant says a line, then goes quiet for some seconds before
            # it asks for approval or carries on. With no reply at all, it is
            # given longer to start.
            elif now - changed >= QUIET_SECONDS and (fresh or self.saw_busy or mine):
                # Search can stop finding the same ID later. Remember the
                # address only across two quiet, tagged reads of this turn.
                if (self.assistant and screen.thread_url and screen.thread_url == previous_url
                        and now - observed >= 0.35 and not screen.draft):
                    self.thread_id = screen.thread_url[len(THREAD_ROOT):]
                return fresh, "settled"
            previous_url = screen.thread_url if not screen.busy and not screen.draft else None
            observed = now
            previous, was_busy = mine, screen.busy
            if now >= deadline:
                return fresh, "waiting"
            self.sleep(min(2, deadline - now))

    def restore(self, *, allow_busy=True):
        """Put the window back on the chat it was showing, unless someone is
        using it by now."""
        if self.origin is None or self.leave_open or self.backend.in_use():
            return
        screen = self.screen()
        if (not screen.ok or screen.approval or screen.draft or screen.chat == self.origin
                or (not allow_busy and screen.busy)):
            return
        if self.tag and replies_after(screen.messages, self.tag) is None:
            return
        if not self.origin or screen.row(self.origin) is not None:
            self.show(self.origin, allow_busy=allow_busy)


class Mac:
    """The Accessibility interface, called directly. macOS only."""

    ATTRIBUTES = ("AXRole", "AXSubrole", "AXDescription", "AXTitle", "AXValue", "AXURL", "AXFrame", "AXChildren")

    def __init__(self, bundle=BUNDLE):
        self.bundle = bundle
        self.cf = self.ax = self.app = None
        self.pid = None
        self.names, self.owned = {}, []
        self.attributes = None
        self.scan_end = None

    def _load(self):
        if self.cf is not None:
            return
        if sys.platform != "darwin":
            raise NotSent("Muse can only be reached on a Mac, through its desktop app")
        pointer, c_long = ctypes.c_void_p, ctypes.c_long
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        ax = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        for name, result, arguments in (
                ("CFStringCreateWithCString", pointer, [pointer, ctypes.c_char_p, ctypes.c_uint32]),
                ("CFStringGetLength", c_long, [pointer]),
                ("CFStringGetCString", ctypes.c_bool, [pointer, ctypes.c_char_p, c_long, ctypes.c_uint32]),
                ("CFGetTypeID", ctypes.c_ulong, [pointer]),
                ("CFStringGetTypeID", ctypes.c_ulong, []),
                ("CFArrayGetTypeID", ctypes.c_ulong, []),
                ("CFArrayCreate", pointer, [pointer, ctypes.POINTER(pointer), c_long, pointer]),
                ("CFURLGetTypeID", ctypes.c_ulong, []),
                ("CFURLGetString", pointer, [pointer]),
                ("CFArrayGetCount", c_long, [pointer]),
                ("CFArrayGetValueAtIndex", pointer, [pointer, c_long]),
                ("CFRelease", None, [pointer])):
            function = getattr(cf, name)
            function.restype, function.argtypes = result, arguments
        for name, result, arguments in (
                ("AXIsProcessTrusted", ctypes.c_bool, []),
                ("AXUIElementCreateApplication", pointer, [ctypes.c_int]),
                ("AXUIElementSetMessagingTimeout", ctypes.c_int, [pointer, ctypes.c_float]),
                ("AXUIElementCopyAttributeValue", ctypes.c_int, [pointer, pointer, ctypes.POINTER(pointer)]),
                ("AXUIElementCopyMultipleAttributeValues", ctypes.c_int,
                 [pointer, pointer, ctypes.c_uint32, ctypes.POINTER(pointer)]),
                ("AXUIElementSetAttributeValue", ctypes.c_int, [pointer, pointer, pointer]),
                ("AXUIElementPerformAction", ctypes.c_int, [pointer, pointer]),
                ("AXValueGetTypeID", ctypes.c_ulong, []),
                ("AXValueGetValue", ctypes.c_bool, [pointer, ctypes.c_uint32, pointer]),
                ("CGEventCreateKeyboardEvent", pointer, [pointer, ctypes.c_uint16, ctypes.c_bool]),
                ("CGEventPostToPid", None, [ctypes.c_int, pointer])):
            function = getattr(ax, name)
            function.restype, function.argtypes = result, arguments
        self.cf, self.ax = cf, ax
        # The name cache owns the strings for the life of this backend.
        names = (pointer * len(self.ATTRIBUTES))(*(self._name(key) for key in self.ATTRIBUTES))
        self.attributes = cf.CFArrayCreate(None, names, len(names), None)

    def _remaining(self):
        if self.scan_end is None:
            return AX_MESSAGE_SECONDS
        left = self.scan_end - time.monotonic()
        if left <= 0:
            raise Unrecognised("Reading the Muse window took too long. Show a shorter chat and check again.")
        return min(AX_MESSAGE_SECONDS, left)

    def _values(self, element):
        """One cross-process call per node. Child refs live until the next tree."""
        out = ctypes.c_void_p()
        if self.attributes:
            error = self.ax.AXUIElementCopyMultipleAttributeValues(
                element, self.attributes, 0, ctypes.byref(out))
            _check_read(error)
            if out.value:
                self.owned.append(out.value)
                if not error and self.cf.CFArrayGetCount(out.value) == len(self.ATTRIBUTES):
                    return [self.cf.CFArrayGetValueAtIndex(out.value, index)
                            for index in range(len(self.ATTRIBUTES))]
        # Some Accessibility providers implement only the single-value API.
        return [self._copy(element, key) for key in self.ATTRIBUTES]

    def _string(self, text):
        return self.cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)

    def _name(self, text):
        if text not in self.names:
            self.names[text] = self._string(text)
        return self.names[text]

    def _copy(self, element, attribute):
        out = ctypes.c_void_p()
        self._remaining()
        error = self.ax.AXUIElementCopyAttributeValue(element, self._name(attribute), ctypes.byref(out))
        _check_read(error)
        if error or not out.value:
            return None
        self.owned.append(out.value)
        return out.value

    def _text(self, ref):
        if not ref:
            return ""
        kind = self.cf.CFGetTypeID(ref)
        if kind == self.cf.CFURLGetTypeID():
            ref, kind = self.cf.CFURLGetString(ref), self.cf.CFStringGetTypeID()
        if not ref or kind != self.cf.CFStringGetTypeID():
            return ""
        size = self.cf.CFStringGetLength(ref) * 4 + 1
        buffer = ctypes.create_string_buffer(size)
        if not self.cf.CFStringGetCString(ref, buffer, size, 0x08000100):
            return ""
        return buffer.value.decode("utf-8", "replace")

    def _span(self, ref):
        frame = (ctypes.c_double * 4)()
        if (not ref or self.cf.CFGetTypeID(ref) != self.ax.AXValueGetTypeID()
                or not self.ax.AXValueGetValue(ref, 3, ctypes.byref(frame))):
            return ""
        return "%g,%g" % (frame[1], frame[1] + frame[3])

    def _release(self):
        for ref in self.owned:
            self.cf.CFRelease(ref)
        self.owned = []

    def _find(self):
        out = subprocess.run(["lsappinfo", "info", "-only", "pid", self.bundle],
                             capture_output=True, text=True, timeout=10, check=False).stdout
        digits = "".join(c for c in out.partition("=")[2] if c.isdigit())
        return int(digits) if digits else None

    def prepare(self, launch=True):
        """Check the Mac can be used and Muse is running. True if it had to be
        started, so the caller knows to allow it time to load."""
        self._load()
        if not self.ax.AXIsProcessTrusted():
            raise NotSent("the app running this (your terminal or coding app) needs Accessibility permission: "
                          "System Settings, Privacy & Security, Accessibility")
        state = subprocess.run(["ioreg", "-n", "Root", "-d1"], capture_output=True, text=True,
                               timeout=10, check=False).stdout
        state = state.replace(" ", "")
        if '"CGSSessionScreenIsLocked"=Yes' in state or '"IOConsoleLocked"=Yes' in state:
            raise NotSent("the Mac is locked; unlock it and try again")
        pid, started = self._find(), False
        if pid is None:
            if not launch:
                raise NotSent("open Muse and show the chat, then check again")
            self.reopen()
            started = True
            for _ in range(40):
                time.sleep(0.5)
                pid = self._find()
                if pid is not None:
                    break
            if pid is None:
                raise NotSent("the Muse app is not installed or did not start")
        if pid != self.pid:
            self._release()
            if self.app:
                self.cf.CFRelease(self.app)
            self.pid = pid
            self.app = self.ax.AXUIElementCreateApplication(pid)
            if not self.app:
                self.app = self.pid = None
                raise NotSent("Muse could not be reached. Open the app and check the chat.")
        return started

    def reopen(self):
        # -g: opened behind whatever the person is doing.
        subprocess.run(["open", "-g", "-b", self.bundle], capture_output=True, timeout=20, check=False)

    def enable_electron_tree(self):
        """Ask this running Electron app to expose its tree. Grants no OS permissions."""
        enabled = ctypes.c_void_p.in_dll(self.cf, "kCFBooleanTrue")
        return self.ax.AXUIElementSetAttributeValue(
            self.app, self._name("AXManualAccessibility"), enabled) == 0

    def tree(self, *, skip_contents=(), retry_interrupted=False):
        if self.app is None:
            self.prepare()
        self._release()
        count = [0]
        self.scan_end = time.monotonic() + AX_SNAPSHOT_SECONDS

        def read(element, depth):
            count[0] += 1
            if depth > 80 or count[0] > 20000:
                raise Unrecognised("Muse's window is too large to verify safely. Show a shorter chat.")
            remaining = self._remaining()
            error = self.ax.AXUIElementSetMessagingTimeout(element, remaining) if element else None
            if error == -25202:
                raise Redraw("Muse could not verify a window control. Check the visible chat.")
            if error != 0:
                raise Unrecognised("Muse could not verify a window control. Check the visible chat.")
            raw_role, sub, desc, title, value, url, frame, array = self._values(element)
            self._remaining()
            role = self._text(raw_role)
            if not role:
                raise Unrecognised("Muse returned an incomplete window. Check the visible chat.")
            if role == "AXTextArea" and (not value or self.cf.CFGetTypeID(value) != self.cf.CFStringGetTypeID()):
                # An unavailable attribute must not be mistaken for an empty draft.
                raise Unrecognised("Muse did not expose the message box contents. Check the draft in Muse.")
            node = Node(role, self._text(sub), self._text(desc), self._text(title), self._text(value),
                        self._text(url) if role == "AXLink" or (self.bundle == BUNDLE and role == "AXWebArea") else "",
                        self._span(frame) if role in ("AXStaticText", "AXLink") else "", element)
            if role == "AXMenuBar" or node.sub in skip_contents:
                return node
            if array and self.cf.CFGetTypeID(array) == self.cf.CFArrayGetTypeID():
                for index in range(self.cf.CFArrayGetCount(array)):
                    node.children.append(read(self.cf.CFArrayGetValueAtIndex(array, index), depth + 1))
            return node

        try:
            # Muse may replace a whole subtree as a new side chat opens.
            # Repeat only the read, never navigation, typing or Send. All
            # attempts share the same time and node budgets.
            for delay in (0.10, 0.20, None):
                try:
                    return read(self.app, 0)
                except (Redraw, InterruptedRead) as exc:
                    self._release()
                    if isinstance(exc, InterruptedRead):
                        # An idle status check may start over once. A handoff
                        # must stop if the app does not answer.
                        if not retry_interrupted:
                            raise
                        retry_interrupted = False
                    if delay is None or self._remaining() <= delay:
                        raise
                    time.sleep(delay)
        finally:
            self.scan_end = None

    def press(self, node):
        error = self.ax.AXUIElementPerformAction(node.ref, self._name("AXPress"))
        if error:
            # A result button can contain part of a private prompt.
            raise MuseError("Muse did not accept the selected control (error %d)" % error)

    def search_id(self, node, code):
        if (self.bundle != BUNDLE or not re.fullmatch("[0-9a-f]{8}", code)
                or node.role != "AXTextField" or node.sub != "AXSearchField"
                or node.label != "Search" or node.value):
            raise MuseError("Cannot verify the empty side chat search field.")
        self.set_value(node, code)

    def set_value(self, node, text):
        # Recheck at the point of the write. A missing value does not
        # mean the person left the field empty.
        value = self._copy(node.ref, "AXValue")
        if (not value or self.cf.CFGetTypeID(value) != self.cf.CFStringGetTypeID()
                or self.cf.CFStringGetLength(value) or not self.has_focus(node)):
            raise MuseError("Cannot verify an empty, focused field in Muse. No text was entered.")
        value = self._string(text)
        try:
            error = self.ax.AXUIElementSetAttributeValue(node.ref, self._name("AXValue"), value)
        finally:
            self.cf.CFRelease(value)
        if error:
            raise MuseError("Muse did not accept text in the selected field (error %d)" % error)

    def focus(self, node):
        true = ctypes.c_void_p.in_dll(self.cf, "kCFBooleanTrue")
        self.ax.AXUIElementSetAttributeValue(node.ref, self._name("AXFocused"), true)

    def has_focus(self, node):
        value = self._copy(node.ref, "AXFocused")
        return bool(value) and value == ctypes.c_void_p.in_dll(self.cf, "kCFBooleanTrue").value

    def press_return(self):
        # Posted to the Muse process alone. The app in front never sees it.
        for down in (True, False):
            event = self.ax.CGEventCreateKeyboardEvent(None, 36, down)
            self.ax.CGEventPostToPid(self.pid, event)
            self.cf.CFRelease(event)
            time.sleep(0.05)

    def in_use(self):
        front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=10, check=False)
        if front.returncode or not front.stdout.strip():
            return True
        info = subprocess.run(["lsappinfo", "info", "-only", "bundleid", front.stdout.strip()],
                              capture_output=True, text=True, timeout=10, check=False)
        bundle = info.stdout.partition("=")[2].strip().strip('"')
        if info.returncode or not bundle or bundle == "com.apple.loginwindow":
            return True
        if self.bundle != bundle:
            return False
        idle = subprocess.run(["ioreg", "-r", "-c", "IOHIDSystem", "-d", "1"], capture_output=True, text=True,
                              timeout=10, check=False)
        if idle.returncode:
            return True
        for line in idle.stdout.splitlines():
            if "HIDIdleTime" in line:
                digits = line.rpartition("=")[2].strip()
                return not digits.isdecimal() or int(digits) / 1e9 < IN_USE_SECONDS
        return True
