"""Start the family bank locally or behind a reverse proxy."""

import argparse
import os
from pathlib import Path
from threading import Thread

from waitress import serve

from src.family_bank import create_app, prepare_setup, run_interest_scheduler


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--reset-password", action="store_true",
                     help="Revoke local parent access and create a new setup link")
    args = cli.parse_args()
    base = Path(__file__).resolve().parent
    prefix = os.environ.get("BASE_PATH", "").rstrip("/")
    origin = os.environ.get("PUBLIC_ORIGIN", "").rstrip("/")
    if prefix and not (origin and os.environ.get("DATA_DIR")):
        cli.error("Hosted mode requires PUBLIC_ORIGIN and DATA_DIR")
    if origin and args.reset_password:
        cli.error("--reset-password is only for the local installation")
    data = Path(os.environ.get("DATA_DIR", base / "data"))
    url = (origin or f"http://{args.host}:{args.port}") + prefix
    app = create_app(data / "family.sqlite3", prefix=prefix, origin=origin,
                     setup_digest=os.getenv("PARENT_SETUP_SHA256") if origin else None)
    if not origin:
        setup_file = base / "secrets" / "parents.html"
        with app.app_context():
            if prepare_setup(setup_file, url, args.reset_password):
                print(f"Set the parent password once using {setup_file}", flush=True)
    print(f"Family bank: {url}/", flush=True)
    Thread(target=run_interest_scheduler, args=(app,), name="weekly-interest", daemon=True).start()
    serve(app, host=args.host, port=args.port, max_request_body_size=8192)


if __name__ == "__main__":
    main()
