"""Run one worker and one or more HTTP workers against the same local database."""

import argparse
import os
import sys
import time


def main():
    parser = argparse.ArgumentParser(prog="soxy-store")
    parser.add_argument("command", choices=["serve", "check", "worker"])
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    options = parser.parse_args()
    os.umask(0o077)
    from .provider import UpstreamError
    from .server import configure, create_app
    from .store import StoreError

    try:
        if options.command == "serve":
            from gunicorn.app.wsgiapp import run

            sys.argv = [
                "gunicorn",
                "--bind",
                options.host + ":" + str(options.port),
                "--workers",
                "2",
                "--threads",
                "4",
                "--timeout",
                "180",
                "soxy_store.server:create_app()",
            ]
            run()
            return
        store = configure(os.environ)
        create_app(store)
        if options.command == "check":
            items = store.catalog()["items"]
            store.provider.balance()
            print("Account and RUB balance readable. Offers:", len(items))
            return 0 if items else 1
        while True:
            try:
                store.heartbeat()
                store.drain()
            except (StoreError, UpstreamError) as error:
                print("Worker:", error.code, file=sys.stderr)
                if options.once:
                    return 1
                time.sleep(10)
            if options.once:
                return
            time.sleep(1)
    except KeyError as error:
        print("Missing configuration:", error.args[0], file=sys.stderr)
    except (StoreError, UpstreamError) as error:
        print("Store:", error.code, file=sys.stderr)
    except ValueError:
        print("Invalid configuration", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
