"""Command-line entry point: generate the synthetic sample into a data dir.

Usage:
    python -m app.cli make-sample [DATA_DIR]
    python -m app.cli serve [--port 8000]
"""
from __future__ import annotations

import argparse
import json
import sys

from .app import create_app
from .imaging import generate_sample
from .storage import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yearbook-picker")
    sub = parser.add_subparsers(dest="command", required=True)

    sample_p = sub.add_parser("make-sample", help="generate synthetic sample data")
    sample_p.add_argument("data_dir", nargs="?", default=None)

    serve_p = sub.add_parser("serve", help="run the Flask dev server")
    serve_p.add_argument("--host", default="0.0.0.0")
    serve_p.add_argument("--port", type=int, default=8000)
    serve_p.add_argument("data_dir", nargs="?", default=None)

    args = parser.parse_args(argv)
    if args.command == "make-sample":
        store = Store(args.data_dir)
        state = generate_sample(store)
        token = store.save_state(state)
        print(json.dumps({"images": len(state["images"]),
                          "roster": state["roster"], "token": token},
                         ensure_ascii=False, indent=2))
        print(f"sample written under: {store.data_dir}")
        return 0

    if args.command == "serve":
        store = Store(args.data_dir)
        create_app(store).run(host=args.host, port=args.port)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
