"""Fail on a broken relative link or anchor in the maintained Markdown.

Reads every Markdown file Git tracks, except the bodies of numbered decision
records (docs/adr/NNNN-*.md): those keep their history, links included, and a
link that pointed at a moved document stays as it was (ADR-0054, "Risks").
The ADR index, docs/adr/README.md, is maintained and is checked.

For each inline link `[text](target)` outside code:
- a target with a scheme (`https:`, `mailto:`) is not checked: this is not a
  network check;
- a relative path must exist in the working tree;
- a fragment (`#section`) on a Markdown file, or alone, must match a heading
  of that file, using GitHub's anchor rules, or an explicit `<a id="...">`.

What it does not check: reference-style links (`[text][ref]`), the outer
target of a link around an image (`[![alt](img.png)](target)`), paths written
as code, links in HTML elements other than `<a id>`, and anchors on files that
are not Markdown.
"""

import difflib
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote

ADR_BODY = re.compile(r"^docs/adr/\d{4}-[^/]+\.md$")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
INLINE_CODE = re.compile(r"`+[^`]*`+")
# [text](target "optional title"); target has no spaces, or is in <...>.
LINK = re.compile(r"\[[^\]]*\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
HTML_ID = re.compile(r"<a\s+(?:name|id)=\"([^\"]+)\"")
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lowercase, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # a link keeps its text
    # Emphasis by underscores renders without them; a snake_case word keeps its own.
    text = re.sub(r"(?<!\w)_{1,2}(\S(?:.*?\S)?)_{1,2}(?!\w)", r"\1", text)
    text = text.replace("`", "").strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """Lines outside fenced code blocks, numbered from 1.

    A fence closes only on the character that opened it, at least as long, with
    nothing after it, so a ``` line inside a ```` block stays inside.
    """
    opener = ""
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE.match(line)
        if not opener:
            if match:
                opener = match.group(1)
            else:
                yield number, line
        elif (
            match
            and match.group(1)[0] == opener[0]
            and len(match.group(1)) >= len(opener)
            and not line.strip()[len(match.group(1)) :].strip()
        ):
            opener = ""


def anchors(text: str) -> set[str]:
    """Every anchor a Markdown file defines: headings (with GitHub's -1, -2 suffixes) and <a id>."""
    found: set[str] = set()
    seen: dict[str, int] = {}
    for _, line in prose_lines(text):
        found.update(anchor.lower() for anchor in HTML_ID.findall(line))
        match = HEADING.match(line)
        if match:
            base = slug(match.group(1))
            count = seen.get(base, 0)
            seen[base] = count + 1
            found.add(base if count == 0 else f"{base}-{count}")
    return found


def links(text: str) -> Iterator[tuple[int, str]]:
    """Inline link targets outside code, with their line numbers."""
    for number, line in prose_lines(text):
        for match in LINK.finditer(INLINE_CODE.sub("", line)):
            yield number, match.group(1).strip("<>")


def check_file(root: Path, path: Path, cache: dict[Path, set[str]]) -> list[str]:
    """The broken links of one file, as `path:line: target: reason; how to fix it`."""
    problems: list[str] = []
    rel = path.relative_to(root)
    for number, target in links(path.read_text(encoding="utf-8")):
        if SCHEME.match(target) or target.startswith("//"):
            continue
        file_part, _, fragment = target.partition("#")
        if file_part.startswith("/"):
            resolved = root / file_part.lstrip("/")
        else:
            resolved = path.parent / file_part if file_part else path
        resolved = resolved.resolve()
        if not resolved.exists():
            problems.append(
                f"{rel}:{number}: {target}: no such file; "
                "point the link at where it moved, or remove it"
            )
            continue
        if fragment and resolved.suffix == ".md" and resolved.is_file():
            if resolved not in cache:
                cache[resolved] = anchors(resolved.read_text(encoding="utf-8"))
            # GitHub matches a fragment case-insensitively, after percent-decoding.
            wanted = unquote(fragment).lower()
            if wanted not in cache[resolved]:
                close = difflib.get_close_matches(wanted, sorted(cache[resolved]))
                fix = (
                    "closest: " + ", ".join(f"#{anchor}" for anchor in close)
                    if close
                    else f"no heading of {resolved.name} is close to it"
                )
                problems.append(f"{rel}:{number}: {target}: no such anchor; {fix}")
    return problems


def maintained_markdown(root: Path) -> list[Path]:
    """Tracked Markdown files, minus the bodies of numbered ADRs."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode()
    names = [name for name in listed.split("\0") if name and not ADR_BODY.match(name)]
    return [root / name for name in sorted(names)]


def main() -> int:
    root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, check=True, text=True
        ).stdout.strip()
    )
    files = maintained_markdown(root)
    if not files:
        print("no Markdown file found: is this the repository?", file=sys.stderr)
        return 1
    cache: dict[Path, set[str]] = {}
    problems = [problem for path in files for problem in check_file(root, path, cache)]
    for problem in problems:
        print(problem)
    print(f"{len(files)} file(s) checked, {len(problems)} broken link(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
