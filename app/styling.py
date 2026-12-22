"""The owner's lasting preferences, in one plain text file beside the remix copies.

The file stays on this computer. Only app/style-template.md belongs in the repository.
"""

import os
import re
import uuid
from pathlib import Path

from listening import CheckFailed, require

NAME = "style.md"
TEMPLATE = Path(__file__).with_name("style-template.md")
LIMIT = 3000  # characters sent to the agent, about 750 tokens
LINE = 240
COMMENT = re.compile(r"<!--.*?-->", re.S)
HEADING = re.compile(r"##\s+(.+?)\s*#*\s*$")


def load(path):
    """The file as written, or None if there is none."""
    try:
        require(not path.is_symlink(), f"{path} is a link. Use an ordinary file")
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise CheckFailed(f"Could not read {path}: {e.strerror}") from e
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise CheckFailed(f"Save {path} as UTF-8 text") from e


def store(path, text):
    """Replace the file in one step, so an interruption cannot leave half of it."""
    part = path.with_name(f"{NAME}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(text.encode("utf-8"))
        os.replace(part, path)
    except OSError as e:
        raise CheckFailed(f"Could not write {path}: {e.strerror}") from e
    finally:
        part.unlink(missing_ok=True)


def visible(text):
    """Lines with comments blanked out. Line numbers match the file."""
    return COMMENT.sub(lambda m: "\n" * m[0].count("\n"), text).split("\n")


def heading(line):
    found = HEADING.match(line)
    return found[1] if found else None


def plain(line):
    return " ".join(re.sub(r"^\s*[-*+]\s+", "", line).split())


def essence(text):
    """What the agent needs: no comments, blank lines, title or empty sections."""
    out, title = [], None
    for line in visible(text or ""):
        line = line.rstrip()
        if heading(line):
            title = line
        elif line and not line.startswith("# "):
            if title:
                out.append(title)
                title = None
            out.append(line)
    return "\n".join(out)


def brief(text):
    result = essence(text)
    if len(result) > LIMIT:
        cut = result.rfind("\n", 0, LIMIT)
        result = result[: cut if cut > 0 else LIMIT]
        result += f"\n(Cut at {LIMIT} characters. Ask the owner to shorten {NAME}.)"
    return result


def change(text, add=None, section=None, remove=None):
    """Add, remove or replace one line and leave every other line alone."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    shown = visible("\n".join(lines))
    at = None
    if remove is not None:
        wanted = plain(remove).casefold()
        hits = [
            i
            for i, line in enumerate(shown)
            if wanted and plain(line).casefold() == wanted and not line.startswith("#")
        ]
        require(
            len(hits) == 1,
            f"{len(hits)} lines match remove. Copy one full line from style()",
        )
        at = hits[0]
        del lines[at], shown[at]
    if add is not None:
        entry = plain(add)
        require(
            entry and len(entry) <= LINE and "<!--" not in entry and "-->" not in entry,
            f"Add one short preference of 1-{LINE} characters",
        )
        if entry.casefold() not in (plain(line).casefold() for line in shown):
            if at is None or section is not None:
                at = position(lines, shown, plain(section or "Other").lstrip("# "))
            lines.insert(at, "- " + entry)
    result = "\n".join(lines).rstrip("\n") + "\n"
    if add is not None:
        require(
            len(essence(result)) <= LIMIT,
            f"{NAME} would pass {LIMIT} characters. Remove or shorten a line first",
        )
    return result.replace("\n", newline)


def position(lines, shown, section):
    """The line after the section's last entry. Adds the section when missing."""
    require(1 <= len(section) <= 40, "Use a section name of 1-40 characters")
    starts = [i for i, line in enumerate(shown) if heading(line)]
    for i in starts:
        if heading(shown[i]).casefold() == section.casefold():
            end = next((n for n in starts if n > i), len(lines))
            while end > i + 1 and not lines[end - 1].strip():
                end -= 1
            return end
    while lines and not lines[-1].strip():
        lines.pop()
    lines += ["", f"## {section}"]
    return len(lines)


def update(folder, add=None, section=None, remove=None):
    path = Path(folder) / NAME
    text = load(path)
    before = text
    if text is None:
        text = TEMPLATE.read_text(encoding="utf8")
    if add is not None or remove is not None:
        text = change(text, add, section, remove)
    if text != before:
        store(path, text)
    return dict(path=str(path), style=brief(text))


def current(folder):
    """For status. A problem with this file must never block work on a song."""
    try:
        text = brief(load(Path(folder) / NAME))
        return dict(style=text) if text else {}
    except CheckFailed as e:
        return dict(style_problem=str(e))
