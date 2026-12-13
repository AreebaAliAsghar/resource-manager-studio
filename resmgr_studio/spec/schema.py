"""JSON Schema export for device specs (spec §2.4).

Run ``python -m resmgr_studio.spec.schema`` to regenerate
``schema/device-spec.schema.json``. A test checks that the committed file is
up to date.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from resmgr_studio.spec.models import DeviceSpec

SCHEMA_ID = "https://github.com/AreebaAliAsghar/resource-manager-studio/schema/device-spec.schema.json"
DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / "schema" / "device-spec.schema.json"


def json_schema() -> dict[str, Any]:
    schema = DeviceSpec.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "ResMgr Studio device specification",
        **{k: v for k, v in schema.items() if k != "title"},
    }


def render() -> str:
    return json.dumps(json_schema(), indent=2) + "\n"


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUTPUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(), encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
