#!/usr/bin/env python3
"""Recalculate the workbook's live formulas with LibreOffice (P51).

openpyxl writes formulas, not cached values, so a raw file reader
shows blanks for the formula cells. This step opens the built workbook
in LibreOffice (headless), which calculates every formula, and saves
the result as outputs/.recalc/anomaly_workbook_SAMPLE.xlsx.
src/checks.py then reads the calculated values from that copy and
compares them with the Python numbers.

The recalc copy is a local verification artefact, like the .db:
it is NOT uploaded to GitHub. If LibreOffice is not installed, this
script says so plainly and exits non-zero.

Run: python3 src/recalc.py   (after src/build_workbook.py)
Output: outputs/.recalc/anomaly_workbook_SAMPLE.xlsx
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = ROOT / "outputs" / "anomaly_workbook_SAMPLE.xlsx"
RECALC_DIR = ROOT / "outputs" / ".recalc"
RECALC = RECALC_DIR / "anomaly_workbook_SAMPLE.xlsx"


def main():
    if not WORKBOOK.exists():
        print(f"workbook not found: {WORKBOOK}\n"
              "run `python3 src/build_workbook.py` first.")
        sys.exit(1)
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice is None:
        print("LibreOffice is not installed, so the formulas cannot be "
              "recalculated here.\nInstall LibreOffice and re-run "
              "`python3 src/recalc.py`.")
        sys.exit(1)
    RECALC_DIR.mkdir(parents=True, exist_ok=True)
    if RECALC.exists():
        RECALC.unlink()  # never verify against a stale recalc copy
    profile = tempfile.mkdtemp(prefix="p51-recalc-profile-")
    try:
        subprocess.run(
            [soffice, "--headless", "--calc",
             f"-env:UserInstallation=file://{profile}",
             "--convert-to", "xlsx", "--outdir", str(RECALC_DIR),
             str(WORKBOOK)],
            check=True, capture_output=True, text=True,
            timeout=300)
    except subprocess.TimeoutExpired:
        print("LibreOffice recalc timed out after 300s; no recalc "
              "copy was verified.")
        sys.exit(1)
    except subprocess.CalledProcessError as e:
        print("LibreOffice recalc failed:")
        print(e.stdout)
        print(e.stderr, file=sys.stderr)
        sys.exit(1)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if not RECALC.exists():
        print("LibreOffice finished but wrote no recalc copy.")
        sys.exit(1)
    print(f"wrote {RECALC} (formulas recalculated by LibreOffice)")


if __name__ == "__main__":
    main()
