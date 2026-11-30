"""Write ShopLite's OpenAPI document to openapi.json (CI checks it is current)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from shoplite.app import create_app

OUT = Path(__file__).with_name("openapi.json")

if __name__ == "__main__":
    spec = json.dumps(create_app(test_mode=True).openapi(), indent=2, sort_keys=True) + "\n"
    if "--check" in sys.argv:
        if OUT.read_text(encoding="utf-8") != spec:
            sys.exit("openapi.json is out of date: run `make openapi`")
        print("openapi.json is up to date")
    else:
        OUT.write_text(spec, encoding="utf-8")
        print(f"wrote {OUT}")
