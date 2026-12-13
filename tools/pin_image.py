"""Read or move prod's pin of the code location image (ADR-0060).

The `deploy` job of .github/workflows/images.yml runs this after it publishes an
image built from main, so a merge reaches prod without a second pull request:

    python tools/pin_image.py current infra/dagster-prod/values.yaml
    python tools/pin_image.py set infra/dagster-prod/values.yaml <commit sha> <digest>

`current` prints the commit the pinned image was built from; the job compares it
with the new commit so that a slower build of an older commit never moves prod
back. `set` rewrites the one `tag:` line of the image, `<commit sha>@<digest>`,
and nothing else in the file.

It fails, naming the cause, when the file does not hold exactly one pin of the
image in that form, or when the commit or digest is malformed: a pin it cannot
read unambiguously is never guessed at.
"""

import re
import sys
from pathlib import Path

REPOSITORY = "ghcr.io/filipefantini/lagom-orchestration"

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# The image's `repository:` line, any comment lines, then its `tag:` line with the
# commit and the digest in double quotes, as infra/dagster-prod/values.yaml writes it.
_PIN = re.compile(
    r"(?P<head>^[ \t]*repository:[ \t]*" + re.escape(REPOSITORY) + r"[ \t]*\n"
    r"(?:[ \t]*#.*\n)*"
    r'[ \t]*tag:[ \t]*")(?P<sha>[0-9a-f]{40})@(?P<digest>sha256:[0-9a-f]{64})(?P<tail>"[ \t]*$)',
    re.MULTILINE,
)


class PinError(ValueError):
    """The file or the arguments do not describe one unambiguous pin."""


def _only_pin(text: str) -> re.Match[str]:
    matches = list(_PIN.finditer(text))
    if len(matches) != 1:
        raise PinError(
            f"expected exactly one pin of {REPOSITORY} written as "
            f'`tag: "<commit sha>@sha256:<digest>"`, found {len(matches)}'
        )
    return matches[0]


def current(text: str) -> str:
    """The commit the pinned image was built from."""
    return _only_pin(text)["sha"]


def pin(text: str, sha: str, digest: str) -> str:
    """`text` with the image pinned to `sha@digest`; every other byte unchanged."""
    if not SHA.fullmatch(sha):
        raise PinError(f"not a full commit sha: {sha!r}")
    if not DIGEST.fullmatch(digest):
        raise PinError(f"not an image digest (sha256:<64 hex>): {digest!r}")
    match = _only_pin(text)
    return text[: match.start("sha")] + f"{sha}@{digest}" + text[match.end("digest") :]


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "current":
        print(current(Path(argv[1]).read_text()))
        return 0
    if len(argv) == 4 and argv[0] == "set":
        path = Path(argv[1])
        path.write_text(pin(path.read_text(), argv[2], argv[3]))
        return 0
    print(
        "usage: pin_image.py current <values.yaml>\n"
        "       pin_image.py set <values.yaml> <commit sha> <digest>",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except PinError as error:
        print(f"pin_image: {error}", file=sys.stderr)
        sys.exit(1)
