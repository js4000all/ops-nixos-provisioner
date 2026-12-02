"""Local bootstrap diagnostics; lifecycle orchestration comes later."""
import argparse
import math
import sys

from .callback import CallbackReceiver
from .session import Session


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("listen-local", help="receive a simulated callback on loopback")
    demo.add_argument("hostname")
    demo.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be positive")
    try:
        session = Session(args.hostname)
        with CallbackReceiver(session) as receiver:
            host, port = receiver.address
            # Explicit local diagnostic output only; never log production tokens.
            print(f"Local callback URL: http://{host}:{port}{session.callback_path}", flush=True)
            print(f"hostname={session.hostname}\ninstance_id={session.instance_id}", flush=True)
            result = receiver.wait(args.timeout)
            print(f"Callback received for {result.hostname} (not Bootstrap Ready)")
        return 0
    except (ValueError, OSError, TimeoutError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
