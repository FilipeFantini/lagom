from pathlib import Path

import pytest

from pin_image import REPOSITORY, PinError, current, main, pin

OLD_SHA = "a" * 40
OLD_DIGEST = "sha256:" + "b" * 64
NEW_SHA = "c" * 40
NEW_DIGEST = "sha256:" + "d" * 64

VALUES = f"""\
dagster-user-deployments:
  deployments:
    - name: lagom
      image:
        repository: {REPOSITORY}
        # A comment between the two lines, as the real file has.
        tag: "{OLD_SHA}@{OLD_DIGEST}"
        pullPolicy: IfNotPresent
"""


def test_current_reads_the_commit_of_the_pinned_image() -> None:
    assert current(VALUES) == OLD_SHA


def test_pin_changes_only_the_tag() -> None:
    moved = pin(VALUES, NEW_SHA, NEW_DIGEST)

    assert moved == VALUES.replace(f"{OLD_SHA}@{OLD_DIGEST}", f"{NEW_SHA}@{NEW_DIGEST}")
    assert current(moved) == NEW_SHA


def test_the_real_prod_values_hold_one_readable_pin() -> None:
    values = Path(__file__).resolve().parents[2] / "infra" / "dagster-prod" / "values.yaml"

    sha = current(values.read_text())

    assert len(sha) == 40


@pytest.mark.parametrize(
    "text",
    [
        VALUES.replace(REPOSITORY, "ghcr.io/filipefantini/other"),
        VALUES + VALUES,
        VALUES.replace(f"{OLD_SHA}@", "latest@"),
        VALUES.replace(f"@{OLD_DIGEST}", ""),
    ],
    ids=["other image", "two pins", "tag not a commit", "no digest"],
)
def test_a_file_without_exactly_one_readable_pin_is_refused(text: str) -> None:
    with pytest.raises(PinError, match="exactly one pin"):
        pin(text, NEW_SHA, NEW_DIGEST)


@pytest.mark.parametrize(
    ("sha", "digest", "message"),
    [
        ("c" * 7, NEW_DIGEST, "full commit sha"),
        ("C" * 40, NEW_DIGEST, "full commit sha"),
        (NEW_SHA, "d" * 64, "image digest"),
        (NEW_SHA, "sha256:" + "d" * 63, "image digest"),
    ],
)
def test_a_malformed_commit_or_digest_is_refused(sha: str, digest: str, message: str) -> None:
    with pytest.raises(PinError, match=message):
        pin(VALUES, sha, digest)


def test_the_command_line_reads_and_writes_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    values = tmp_path / "values.yaml"
    values.write_text(VALUES)

    assert main(["set", str(values), NEW_SHA, NEW_DIGEST]) == 0
    assert main(["current", str(values)]) == 0

    assert capsys.readouterr().out == f"{NEW_SHA}\n"


def test_the_command_line_refuses_unknown_arguments() -> None:
    assert main(["move", "values.yaml"]) == 2
