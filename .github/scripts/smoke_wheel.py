import os
import subprocess
import sys


def run_test(name, cmd, env):
    print(f"::group::{name}")
    result = subprocess.run(cmd, env=env, text=True, capture_output=True)
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    print(f"exit_code={result.returncode}")
    print("::endgroup::")
    return result.returncode


def main():
    env = os.environ.copy()
    tests = [
        ("entrypoint import", [sys.executable, "-c", "import CGS"]),
        ("check mode startup", [sys.executable, "-c", "import CGS; CGS.start()"]),
        (
            "webengine runtime assets",
            [
                sys.executable,
                "-c",
                (
                    "import importlib.metadata as md; "
                    "from packaging.version import Version; "
                    "dist = md.distribution('PySide6-WebEngine'); "
                    "assert Version(dist.version) >= Version('6.12.1.140'), f'Unpatched PySide6-WebEngine=={dist.version}'; "
                    "files = [dist.locate_file(f) for f in (dist.files or [])]; "
                    "paks = [p for p in files if p.name == 'qtwebengine_resources.pak' and p.is_file() and p.stat().st_size > 0]; "
                    "ext_bins = [p for p in files if p.name.startswith('QtWebEngineCore') and p.suffix.lower() in {'.pyd', '.so'} and p.is_file() and p.stat().st_size > 0]; "
                    "core_libs = [p for p in files if p.is_file() and p.stat().st_size > 0 and (p.name == 'Qt6WebEngineCore.dll' or p.name.startswith('libQt6WebEngineCore.so') or (p.name == 'QtWebEngineCore' and 'QtWebEngineCore.framework' in p.parts))]; "
                    "assert paks and ext_bins and core_libs, f'Missing WebEngine runtime assets: paks={paks}, ext={ext_bins}, core={core_libs}'; "
                    "print(f'PySide6-WebEngine=={dist.version} runtime ok ({len(paks)} pak, {len(ext_bins)} ext, {len(core_libs)} core)')"
                ),
            ],
        ),
        ("cli help", ["cgs-cli", "--help"]),
    ]

    failures = []
    for name, cmd in tests:
        if run_test(name, cmd, env) != 0:
            failures.append(name)

    if failures:
        raise SystemExit(f"Smoke tests failed: {', '.join(failures)}")


if __name__ == "__main__":
    main()
