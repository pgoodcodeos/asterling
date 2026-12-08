"""Local JSON-lines interface for the macOS desktop app."""

import json
import os
import sys

from asterling_finance.desktop.session import Session
from asterling_finance.error_reporting import configure_logging, report_exception


def main():
    configure_logging(os.environ.get("ASTERLING_LOG_DIR"))
    session = Session(ledger_page_size=250)
    try:
        for line in sys.stdin:
            try:
                result = session.dispatch(json.loads(line))
            except Exception as exc:
                report_exception("Desktop action failed", exc)
                result = {"kind": "error", "title": "ASterling Finance", "detail": str(exc)}

            print(json.dumps(result, ensure_ascii=True), flush=True)
    finally:
        session.shutdown()


if __name__ == "__main__":
    main()
