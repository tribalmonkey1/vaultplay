"""Folder-name cleanup strips repacker/release tags, however they're written."""
import os, sys
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
from scanner import clean_folder_name as clean
ok = True
cases = {
    "Hades - El Amigo": "Hades", "Hades - El Amigos": "Hades", "Hades - ElAmigos": "Hades",
    "Hades MULTi16-ElAmigos": "Hades", "Hades - Fitgirl": "Hades", "Hades - FitGirl Repack": "Hades",
    "Hades-FitGirl": "Hades", "Hades – FitGirl": "Hades", "Hades [FitGirl Repack]": "Hades",
    "Hades v1.2 - Fitgirl": "Hades", "Hades-(12345) - El Amigo": "Hades",
    "Ys IX Monstrum Nox-(56082)": "Ys IX Monstrum Nox",
    # words that are part of a title stay
    "Amigo Quest": "Amigo Quest", "Fitgirl Simulator": "Fitgirl Simulator", "El Amigo": "El Amigo",
}
for raw, want in cases.items():
    got = clean(raw); ok &= got == want
    print(("PASS " if got == want else "FAIL ") + f"{raw!r} -> {got!r}" + ("" if got == want else f" (want {want!r})"))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
