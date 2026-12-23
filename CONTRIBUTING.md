# Contributing to ASterling Finance

Run development and build commands from the project root. macOS builds require a full repository checkout.

All three apps use [the shared desktop session](core/asterling_finance/desktop/session.py). Windows and GTK call it on a background thread. The macOS app sends the same requests as newline-delimited JSON to the worker in `macos/worker.py` during development and to the bundled worker in release builds. Menu actions such as `ledger.reconcile` resolve to `action_reconcile` in the matching Python module, so changes to bookkeeping workflows belong there.

## Windows development

Use 64-bit Python 3.12 and the Microsoft Visual C++ x64 runtime. From PowerShell in the repository root, run

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[reports]" "wxPython>=4.2,<5"
.\windows\ASterling.cmd
```

The launcher accepts a database path and optional statement files. Run the native control tests with
`.\.venv\Scripts\python.exe windows\test_gui.py` from the repository root. They use temporary books.

## macOS development

Use macOS 15 or later, Swift 6, and Python 3.10 or later.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[reports]'
ASTERLING_PYTHON="$PWD/.venv/bin/python" swift run --package-path macos ASterling
```

## Linux development

The app uses Python 3.10+, GTK 4.8+, and Matplotlib 3.6+. On Debian 12 or Ubuntu 24.04:

```sh
sudo apt install gir1.2-gtk-4.0 python3-gi python3-venv python3-matplotlib
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install '.[reports]'
.venv/bin/asterling-finance
```

## Install Linux from source

Install the system packages listed under [Linux development](#linux-development). Extract `ASterling-Finance-*-source.tar.gz` and open a terminal in the folder it creates. Run `bash scripts/install-linux.sh` as your regular user. The same command works from a repository checkout. The installer downloads Python build dependencies, installs the app under `${XDG_DATA_HOME:-$HOME/.local/share}/asterling-finance`, and adds **ASterling Finance** to your application menu.

To upgrade, extract the newer source archive and run its installer. To uninstall a source installation, remove `asterling-finance/`, `applications/org.asterling.Finance.desktop`, and `icons/hicolor/128x128/apps/org.asterling.Finance.png` from your data directory (`$XDG_DATA_HOME` or `~/.local/share` by default). For installations from a `.deb`, use `sudo apt remove asterling-finance`. The default books and backups are in `~/.asterling`.

## Tests and sample data

With the development environment set up for your platform, run the Python tests and optionally generate sample books. Use new paths for the sample databases.

```sh
PYTHONPATH=core:linux .venv/bin/python -m unittest discover -s tests -t .
PYTHONPATH=core .venv/bin/python -m scripts.create_demo_database /tmp/asterling-demo.db
PYTHONPATH=core .venv/bin/python -m scripts.create_demo_database --business /tmp/asterling-business.db
```

On macOS, run `ASTERLING_PYTHON="$PWD/.venv/bin/python" swift test --package-path macos` for the Swift integration test. On Linux, run the GTK tests with a display.

```sh
G_DEBUG=fatal-criticals GSK_RENDERER=cairo PYTHONPATH=core:linux .venv/bin/python -m unittest tests.test_gtk
```

On a headless Linux machine, install `xvfb` and `xauth` and prefix the GTK command with `xvfb-run -a env`.

## Property register

Schema 4 adds `tracked_assets` and `asset_events` to books on schema 1 or 2. It rebuilds the schema 3 preview register without replaying ledger postings. Opening an older book creates a pre-upgrade backup. Keep the SQL resources in the Python package and all three platform builds. Users link existing and imported transactions to assets through the desktop workflows.

Use `FinanceService.property` for individual tangible assets. The existing `FinanceService.assets` posts account-level entries, including intangible activity. Each register event allocates an amount to a posting or split, or describes an opening allocation or nonfinancial action. Use integer cents and run compound writes inside the connection's atomic context. Query snapshots by date for historical reports. The ledger holds net balances and the register supplies the cost, depreciation and impairment breakdown.

Exercise migration, transfer peers, locked periods, split allocations, correction rollback, repeated scheduling and dated reports with the `tests/test_property_*.py` suites. All three desktop clients share these commands.

## Windows release packages

Build on x64 Windows with Python 3.12 and the Visual Studio 2022 C++ x64 build tools, including the redistributable runtime files. The builder looks for the app-local Visual C++ DLLs beside the base Python executable or under the Visual Studio 2022 installation in Program Files. Use a clean virtual environment to keep unrelated packages out of the bundle.

```powershell
py -3.12 -m venv .venv-release
$python = ".\.venv-release\Scripts\python.exe"
& $python -m pip install -r windows\requirements-build.txt
& $python -m pip install . --no-deps
& $python -m unittest discover -s tests -t .
& $python windows\test_gui.py -v
& $python scripts\build_windows.py
& $python scripts\smoke_windows_release.py dist\windows
```

The builder creates a portable x64 ZIP and `SHA256SUMS-windows.txt`. For a repeat build, use `--output` with a fresh directory and pass it to the smoke script. For a release, pass `--tag v<version>` to check the tag against both version sources.

The smoke script verifies the checksum and packaged resources, extracts to a temporary path with spaces, and runs the windowed executable with a clean profile and a system-only PATH. It creates a disposable book, saves a transaction through the native controls, loads the manual, renders a chart, exports a PDF, and checks the saved transaction after shutdown.

**Windows checks and release package** runs on branch pushes and pull requests through the desktop checks, and can also run manually. Before publishing, extract the ZIP on a clean x64 Windows machine, start the app from Explorer, and check the ledger and dialogs at 100% and higher display scaling. The portable executable is unsigned.

## macOS release images

Build on the target architecture with macOS 15 or later and Python 3.13 linked against OpenSSL 3. If the active Command Line Tools SDK lacks the SwiftUI macro plugin, build with `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`.

```sh
python3.13 -m venv .venv-release
.venv-release/bin/python -c 'import ssl; print(ssl.OPENSSL_VERSION)'
.venv-release/bin/python -m pip install '.[reports]' 'PyInstaller>=6.11,<7'
.venv-release/bin/python scripts/build_macos.py --dmg
```

The app and DMG go to `dist/`. For repeat builds, pass `--output` with a fresh directory so you can keep the previous artifacts. The builder signs ad hoc by default. For distribution with Developer ID, pass `--identity` and follow Apple’s notarization instructions. [Apple’s distribution guide](https://developer.apple.com/documentation/xcode/packaging-mac-software-for-distribution)

For a local installation test, use `--dmg --unsigned-dmg --output dist/unsigned-dmg-test`. This leaves the disk image unsigned and still signs and verifies the app bundle inside it.

Mount the image and smoke-test the mounted app from the project root. The test checks startup, a sample transaction, and PDF export from the bundled worker.

```sh
codesign --verify --deep --strict "/Volumes/ASterling Finance/ASterling Finance.app"
.venv-release/bin/python scripts/smoke_macos_release.py "/Volumes/ASterling Finance/ASterling Finance.app"
```

To prepare the local Apple silicon DMG for upload, generate and check its checksum from the output directory. For Intel, use `x86_64` in both filenames.

```sh
shasum -a 256 ASterling-Finance-0.4.1-arm64.dmg > SHA256SUMS-macos-arm64.txt
shasum -a 256 --check SHA256SUMS-macos-arm64.txt
```

The **macOS release images** workflow builds on native Apple silicon and Intel runners. Each passing job uploads the verified DMG and checksum as a workflow artifact.

## Linux release packages

Build on Linux with Python 3.12 or later and the dependencies from [Linux development](#linux-development). On Ubuntu 24.04, install the packaging tools and run the following checks.

```sh
sudo apt install python3-setuptools python3-wheel dpkg-dev desktop-file-utils lintian
/usr/bin/python3 scripts/build_linux.py
lintian --fail-on error,warning dist/linux/asterling-finance_*_all.deb
(cd dist/linux && sha256sum --check SHA256SUMS-linux.txt)
```

The builder writes a `.deb`, a source archive, and `SHA256SUMS-linux.txt` to `dist/linux/`. For repeat builds, use `--output` with a fresh directory and point the commands below to that directory. Smoke-test both packages with a display.

```sh
/usr/bin/python3 scripts/smoke_linux_release.py dist/linux/asterling-finance_*_all.deb
/usr/bin/python3 scripts/smoke_linux_release.py dist/linux/ASterling-Finance-*-source.tar.gz
```

The smoke script extracts the `.deb` or runs the source installer into a temporary directory. It loads the packaged application and uses disposable books to verify GTK startup, statement import and duplicate detection, splits across accounts and categories, reconciliation, backup and restore with receipts, PDF export, and chart rendering. It also checks noncash assets and valuations, the personal General Journal, named equity registers, cash and noncash contributions, equity splits, and reclassification creation, editing, deletion, and restore.

On a headless machine, install `xvfb` and `xauth` and prefix the smoke commands with `xvfb-run -a`. The **Linux release packages** workflow checks `.deb` installation, reinstallation, GTK interactions, and removal on Ubuntu 24.04 on x86-64 and ARM64. It also tests the source installer on x86-64.

The release workflow also installs the package in Debian 12 and runs the GTK interactions and package smoke checks against GTK 4.8. GTK critical messages fail the Linux checks. Before publishing, review the installed ledger, row menu, About dialog, and user guide on X11 and Wayland, including dark mode and large text.

## GitHub release checklist

1. From the repository checkout, match the version in [the Python package](core/asterling_finance/__init__.py) and [project metadata](pyproject.toml), and add `release-notes/v<version>.md` for the matching tag. Database schema version 1 is the first supported baseline.
2. Smoke-test the packages you plan to ship. In a disposable book, import and reconcile a synthetic statement, export a report, and restore a backup. Copy the backup to another platform, open it there, and compare balances and report totals.
3. Confirm the destination is the GitHub repository for the release. Push the release commit and an annotated `v<version>` tag pointing to it. The **Prepare release draft** workflow builds and verifies all three platforms on a tag push. For an existing tag, run **Prepare release draft** from the default branch in Actions and enter the tag. The standalone Windows, Linux, and macOS workflows can still build test packages before tagging.
4. After Windows x64, Linux, and both macOS architectures pass verification, the workflow attaches the packages, source archive, and checksums to one draft release. It uses `release-notes/<tag>.md` when creating the draft if that file exists.
5. Check the draft downloads, keep the Windows and macOS signing and first-launch instructions in the notes, and select **This is a pre-release** before publishing. [GitHub release instructions](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
