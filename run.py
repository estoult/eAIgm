"""Launch the Evolving AI Game Master web app.

Usage:
    python run.py                     # http://127.0.0.1:8765
    python run.py --host 0.0.0.0      # expose on the LAN (trust boundary!)
    python run.py --port 9000 --reload
"""
from __future__ import annotations

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="An Evolving AI Game Master")
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default: 127.0.0.1, local only)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true", help="dev auto-reload")
    args = parser.parse_args()
    uvicorn.run("app.main:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()