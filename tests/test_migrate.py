"""Backup bundle: export/import, secrets opt-in, traversal guard, safety copy.

Offline — temp dirs only. Run: python3 tests/test_migrate.py
"""
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga import migrate

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


def raises(fn):
    try:
        fn()
        return False
    except Exception:
        return True


# ---- source instance ----
src = Path(tempfile.mkdtemp())
(src / "config.json").write_text('{"active":"x"}')
(src / "memory.md").write_text("fact one\nfact two\n")
(src / "user.md").write_text("Lukas\n")
(src / ".env").write_text("SECRET=abc\n")

out_dir = Path(tempfile.mkdtemp())

# ---- export WITHOUT secrets ----
rep = migrate.export_bundle(str(out_dir / "plain.zip"), data_dir=str(src))
check("plain bundle written", (out_dir / "plain.zip").is_file(), True)
check("plain excludes .env", ".env" in rep["files"], False)
with zipfile.ZipFile(out_dir / "plain.zip") as z:
    check("plain manifest app", json.loads(z.read("MANIFEST.json"))["app"], "mahoraga")
    check("plain manifest no secrets",
          json.loads(z.read("MANIFEST.json"))["includes_secrets"], False)
    check("plain zip has no .env", ".env" in z.namelist(), False)

# ---- export WITH secrets ----
rep2 = migrate.export_bundle(str(out_dir / "full.zip"), data_dir=str(src),
                             include_secrets=True)
check("secrets bundle includes .env", ".env" in rep2["files"], True)
with zipfile.ZipFile(out_dir / "full.zip") as z:
    check("secrets zip has .env", ".env" in z.namelist(), True)

# ---- import without secrets into a fresh instance ----
dst = Path(tempfile.mkdtemp())
(dst / "config.json").write_text("OLD")   # pre-existing, to trigger a safety copy
rep3 = migrate.import_bundle(str(out_dir / "full.zip"), data_dir=str(dst))
check("restored memory", (dst / "memory.md").read_text(), "fact one\nfact two\n")
check("restored user", (dst / "user.md").read_text(), "Lukas\n")
check("restored config", (dst / "config.json").read_text(), '{"active":"x"}')
check("skips .env by default", (dst / ".env").exists(), False)
check("reports skipped .env", ".env" in rep3["skipped_secrets"], True)
check("safety copy made", rep3["safety_dir"] is not None
      and (Path(rep3["safety_dir"]) / "config.json").read_text() == "OLD", True)
check("warning present", "sensitive" in rep3["warning"].lower(), True)

# ---- import WITH secrets writes .env mode 600 ----
dst2 = Path(tempfile.mkdtemp())
rep4 = migrate.import_bundle(str(out_dir / "full.zip"), data_dir=str(dst2),
                            include_secrets=True)
check("secrets import wrote .env", (dst2 / ".env").exists(), True)
check("env mode 600", oct((dst2 / ".env").stat().st_mode & 0o777), "0o600")

# ---- path traversal is rejected ----
evil = out_dir / "evil.zip"
with zipfile.ZipFile(evil, "w") as z:
    z.writestr("MANIFEST.json", json.dumps({"app": "mahoraga"}))
    z.writestr("../evil.txt", "x")
check("traversal rejected", raises(lambda: migrate.import_bundle(
    str(evil), data_dir=str(Path(tempfile.mkdtemp())))), True)

# ---- a non-mahoraga zip is rejected ----
other = out_dir / "other.zip"
with zipfile.ZipFile(other, "w") as z:
    z.writestr("MANIFEST.json", json.dumps({"app": "something-else"}))
check("foreign bundle rejected", raises(lambda: migrate.import_bundle(
    str(other), data_dir=str(Path(tempfile.mkdtemp())))), True)

# ---- empty source errors ----
empty = Path(tempfile.mkdtemp())
check("empty export errors", raises(lambda: migrate.export_bundle(
    str(out_dir / "e.zip"), data_dir=str(empty))), True)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all migrate checks passed")
