import argparse
import os
from pathlib import Path

import uvicorn

from .server import create_app

a = argparse.ArgumentParser(prog="python -m reader")
a.add_argument("--host", default="127.0.0.1", help="0.0.0.0 lets other devices on your network in")
a.add_argument("--port", type=int, default=7440)
args = a.parse_args()
root = Path(os.environ.get("READER_DATA", Path(__file__).resolve().parent.parent / "var"))
root.mkdir(parents=True, exist_ok=True)
print(f"Afrikaans reader: http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}")
uvicorn.run(create_app(root), host=args.host, port=args.port, log_level="warning")
