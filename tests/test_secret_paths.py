"""Secret-path guard: attachments, file tools, shell commands, symlinks.

Offline. Uses a temp HOME so it never touches the real ~/.ssh.

Run: python3 tests/test_secret_paths.py
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.core import secret_paths as sp

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


tmp = pathlib.Path(tempfile.mkdtemp())
old_home = os.environ.get("HOME")
os.environ["HOME"] = str(tmp)
try:
    (tmp / ".ssh").mkdir()
    (tmp / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (tmp / ".ssh" / "id_ed25519_gyaanix").write_text("PRIVATE KEY")
    (tmp / ".aws").mkdir()
    (tmp / ".aws" / "credentials").write_text("aws creds")
    (tmp / ".env").write_text("SECRET=x")
    (tmp / "cert.pem").write_text("cert")
    (tmp / "Desktop").mkdir()
    (tmp / "Desktop" / "resume.pdf").write_text("resume")
    (tmp / "innocent").symlink_to(tmp / ".ssh" / "id_ed25519")

    # ---- pure path guard --------------------------------------------------
    for p in ("~/.ssh/id_ed25519", "~/.ssh/id_ed25519_gyaanix",
              "~/.aws/credentials", "~/.env", "~/cert.pem",
              "~/innocent", "/etc/shadow"):
        check(f"sensitive: {p}", bool(sp.is_sensitive_path(p)), True)

    check("normal file allowed", sp.is_sensitive_path("~/Desktop/resume.pdf"), None)
    check("normal dir allowed", sp.is_sensitive_path("~/Desktop"), None)
    check("own module source allowed",
          sp.is_sensitive_path(pathlib.Path(__file__).parent.parent /
                               "mahoraga/core/secret_paths.py"), None)
    check("password.txt blocked", bool(sp.is_sensitive_path("~/password.txt")), True)

    # ---- shell command guard ---------------------------------------------
    for cmd in ("cat ~/.ssh/id_ed25519",
                "cat $HOME/.ssh/id_ed25519",
                "python -c \"open('/home/x/.ssh/id_ed25519').read()\"",
                "grep foo .env",
                "cat ~/.env",
                "cat ~/.bash_history",
                "cat ~/.config/op/secret.json",
                "cat ~/backup.age",
                "ls ~/.aws"):
        check(f"cmd blocked: {cmd}", bool(sp.command_reason(cmd)), True)
    check("normal cmd allowed", sp.command_reason("ls -la"), None)
    check("normal git allowed", sp.command_reason("git status"), None)

    # ---- the tools themselves --------------------------------------------
    from mahoraga.tools.registry import Registry
    from mahoraga.plugins import register_all
    reg = Registry()
    register_all(reg, data_dir=str(tmp / "data"))

    for tool, args in (
        ("read_file", {"path": "~/.ssh/id_ed25519"}),
        ("write_file", {"path": "~/.ssh/authorized_keys", "content": "x"}),
        ("edit_file", {"path": "~/.env", "find": "a", "replace": "b"}),
        ("list_dir", {"path": "~/.ssh"}),
        ("search_files", {"query": "x", "root": "~/.ssh"}),
        ("shell", {"command": "cat ~/.ssh/id_ed25519"}),
    ):
        out = reg.execute(tool, args)
        check(f"{tool} blocks secret", '"error"' in out, True)

    ok = reg.execute("read_file", {"path": str(tmp / "Desktop" / "resume.pdf")})
    check("read_file allows normal file", '"error"' not in ok and "resume" in ok, True)
    ok = reg.execute("shell", {"command": "echo hi"})
    check("shell allows a normal command", '"error"' not in ok, True)
finally:
    if old_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = old_home

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all secret-path checks passed")
