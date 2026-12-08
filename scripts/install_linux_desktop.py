"""Write a per-user desktop entry for the source installation."""

import sys
from pathlib import Path


def install_desktop(application: Path, desktop_dir: Path, template: Path) -> Path:
    executable = str(application / "venv/bin/asterling-finance").replace("\\", "\\\\")
    for character in '"`$':
        executable = executable.replace(character, "\\" + character)

    executable = executable.replace("%", "%%")

    # GIO checks the executable before expanding field codes. Keep the binary
    # name free of percent escapes so paths containing '%' remain launchable.
    command = f'/usr/bin/env "{executable}" %F'
    command = command.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    contents = (
        "\n".join(
            f"Exec={command}" if line.startswith("Exec=") else line
            for line in template.read_text(encoding="utf-8").splitlines()
        )
        + "\n"
    )
    target = desktop_dir / "org.asterling.Finance.desktop"
    target.write_text(contents, encoding="utf-8")
    return target


if __name__ == "__main__":
    install_desktop(*map(Path, sys.argv[1:]))
