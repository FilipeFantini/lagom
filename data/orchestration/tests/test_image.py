"""What the image's environment decides, read from the Dockerfile itself."""

import os
import re
import subprocess
import sys
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def test_dlt_reads_json_without_orjson_in_the_image() -> None:
    """The variable's name is dlt's own: one dlt no longer knows would bring orjson back."""
    found = re.findall(r"^(?:ENV)?\s+DLT_USE_JSON=(\S+)", DOCKERFILE.read_text(), re.MULTILINE)
    assert len(found) == 1
    # A process of its own: dlt chooses the library once, when it is imported.
    ran = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, dlt; from dlt.common.json import json; "
            "print(json._impl_name, 'orjson' in sys.modules)",
        ],
        env={**os.environ, "DLT_USE_JSON": found[0]},
        capture_output=True,
        text=True,
        check=True,
    )
    assert ran.stdout.split() == ["simplejson", "False"]
