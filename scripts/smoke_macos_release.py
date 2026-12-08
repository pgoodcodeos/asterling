"""Smoke-test the desktop app and frozen report writer from a release bundle."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(app: Path) -> None:
    app = app.resolve(strict=True)
    executable = app / "Contents/MacOS/ASterling"
    worker = app / "Contents/Helpers/asterling-core.app/Contents/MacOS/asterling-core"
    if not worker.is_file() or not os.access(worker, os.X_OK):
        raise ValueError("The release bundle is missing its executable finance worker.")

    env = os.environ.copy()
    for key in ("ASTERLING_CORE", "ASTERLING_PYTHON", "PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)

    with TemporaryDirectory(prefix="asterling-release-smoke-") as directory:
        work = Path(directory)
        database = work / "smoke.db"
        report = work / "cash-flow.pdf"
        env["ASTERLING_LOG_DIR"] = str(work / "logs")

        # Generate a fresh font cache using only the fonts shipped in the disk image.
        env["MPLCONFIGDIR"] = str(work / "matplotlib")
        env["MPL_IGNORE_SYSTEM_FONTS"] = "1"
        subprocess.run([executable, "--smoke-test", database], cwd=work, env=env, check=True, timeout=45)
        if not database.is_file() or not database.stat().st_size:
            raise RuntimeError("The app did not create its test database.")

        requests = (
            {"action": "open", "values": {"path": str(database)}},
            {"action": "ledger.account", "values": {"name": "Test Checking", "type": "Checking", "balance": "50.00"}},
            {"action": "ledger.new_transaction", "context": {"account": 1},
                "values": {"date": "2026-11-20", "payee": "Test Customer", "category": "Income", "credit": "25.00"}},
            {"action": "reports.run", "context": {"mode": "cash"},
                "values": {"start": "2026-11-01", "end": "2026-11-30"}},
            {"action": "reports.export", "values": {"path": str(report)}},
        )
        result = subprocess.run([worker], input="".join(json.dumps(item) + "\n" for item in requests),
            stdout=subprocess.PIPE, cwd=work, env=env, text=True, check=True, timeout=45)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        expected = ["dashboard", "dashboard", "dashboard", "table", "notice"]
        if [response["kind"] for response in responses] != expected:
            errors = [response.get("detail", "") for response in responses if response["kind"] == "error"]
            raise RuntimeError(f"The bundled worker returned an unexpected response. {' '.join(errors)}")

        if responses[3]["table"]["rows"] != [["2026-11", "$25.00", "$0.00", "$25.00"]]:
            raise RuntimeError("The bundled worker reported an incorrect cash-flow total.")

        with report.open("rb") as output:
            if output.read(5) != b"%PDF-":
                raise RuntimeError("The bundled worker did not create a PDF report.")

    print("Verified app startup, transaction entry, and PDF export from the bundled worker.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, help="Path to ASterling Finance.app")
    smoke(parser.parse_args().app)
