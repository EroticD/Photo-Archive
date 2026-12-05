# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

"""User administration for Photo Archive: users.json and CLI.

Users are stored in users.json in the project root with scrypt-hashed passwords.
The file must have mode 600 and is never served by the app.

CLI:
  python3 -m server.users add <email> --name "<name>" [--role owner|admin] [--password-stdin]
  python3 -m server.users list
  python3 -m server.users passwd <email> [--password-stdin]
  python3 -m server.users remove <email>
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USERS_FILE = ROOT / "users.json"

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ROLES = ("owner", "admin")
START_HELP = 'python3 -m server.users add <email> --name "<name>" --role owner'

_DUMMY: dict[str, str] = {}


class UsersError(RuntimeError):
    """Error in users.json or the user operation."""


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text, validate=False)


def hash_password(password: str) -> str:
    if not isinstance(password, str) or not password:
        raise UsersError("The password cannot be empty.")
    salt = os.urandom(SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=HASH_BYTES,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    if not isinstance(stored, str):
        return False
    try:
        algo, n, r, p, salt_b64, hash_b64 = (stored or "").split("$")
        if algo != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        if n < 1 or r < 1 or p < 1:
            return False
        salt = _unb64(salt_b64)
        expected = _unb64(hash_b64)
        if not salt or not expected:
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


def dummy_hash() -> str:
    """A valid hash to compare against when the email does not exist, so the
    response time does not reveal whether the account exists."""
    if not _DUMMY:
        _DUMMY["hash"] = hash_password(os.urandom(16).hex())
    return _DUMMY["hash"]


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def normalize_email(email: str) -> str:
    return (email or "").strip().casefold()


def valid_email(email: str) -> bool:
    return bool(EMAIL_RE.match((email or "").strip()))


def load_document(path: Path = USERS_FILE) -> dict:
    if not path.exists():
        raise UsersError(
            f"Missing {path.name}. Create a user with:\n  {START_HELP}"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UsersError(f"Could not read {path.name}: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        raise UsersError(f"{path.name} must be a JSON object with a \"users\" list.")
    for user in data["users"]:
        if not isinstance(user, dict) or not isinstance(user.get("email"), str):
            raise UsersError(f"{path.name} contains an invalid user entry.")
    return data


def save_document(data: dict, path: Path = USERS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def users_by_email(path: Path = USERS_FILE) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for user in load_document(path)["users"]:
        result[normalize_email(user["email"])] = user
    return result


def find_user(email: str, path: Path = USERS_FILE) -> dict | None:
    return users_by_email(path).get(normalize_email(email))


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def add_user(email: str, name: str, role: str, password: str, path: Path = USERS_FILE) -> dict:
    email = (email or "").strip()
    if not valid_email(email):
        raise UsersError(f"Invalid email address: {email!r}")
    if role not in ROLES:
        raise UsersError(f"The role must be one of: {', '.join(ROLES)}.")
    if not (name or "").strip():
        raise UsersError("Name is required (--name).")
    data = load_document(path) if path.exists() else {"users": []}
    key = normalize_email(email)
    if any(normalize_email(u["email"]) == key for u in data["users"]):
        raise UsersError(f"The user {email} already exists.")
    user = {
        "email": email,
        "name": name.strip(),
        "role": role,
        "hash": hash_password(password),
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    data["users"].append(user)
    save_document(data, path)
    return user


def set_password(email: str, password: str, path: Path = USERS_FILE) -> dict:
    data = load_document(path)
    key = normalize_email(email)
    for user in data["users"]:
        if normalize_email(user["email"]) == key:
            user["hash"] = hash_password(password)
            save_document(data, path)
            return user
    raise UsersError(f"No user found with email {email}.")


def remove_user(email: str, path: Path = USERS_FILE) -> dict:
    data = load_document(path)
    key = normalize_email(email)
    for index, user in enumerate(data["users"]):
        if normalize_email(user["email"]) == key:
            removed = data["users"].pop(index)
            save_document(data, path)
            return removed
    raise UsersError(f"No user found with email {email}.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_password(use_stdin: bool) -> str:
    if use_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            raise UsersError("Empty password on stdin.")
        return password
    if not sys.stdin.isatty():
        raise UsersError("No TTY. Use --password-stdin to read the password from stdin.")
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise UsersError("The passwords do not match.")
    if not first:
        raise UsersError("The password cannot be empty.")
    return first


def _cmd_add(args) -> int:
    password = _read_password(args.password_stdin)
    user = add_user(args.email, args.name, args.role, password)
    print(f"Added {user['email']} ({user['role']}).")
    return 0


def _cmd_list(args) -> int:
    data = load_document()
    if not data["users"]:
        print("No users.")
        return 0
    print(f"{'EMAIL':<32} {'NAME':<28} {'ROLE':<8} CREATED")
    for user in data["users"]:
        print(
            f"{user.get('email', ''):<32} {user.get('name', ''):<28} "
            f"{user.get('role', ''):<8} {user.get('created', '')}"
        )
    return 0


def _cmd_passwd(args) -> int:
    password = _read_password(args.password_stdin)
    user = set_password(args.email, password)
    print(f"Updated the password for {user['email']}.")
    return 0


def _cmd_remove(args) -> int:
    user = remove_user(args.email)
    print(f"Removed {user['email']}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m server.users", description="Manage Photo Archive users."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="add a user")
    add.add_argument("email")
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=ROLES, default="admin")
    add.add_argument("--password-stdin", action="store_true")
    add.set_defaults(func=_cmd_add)

    listing = sub.add_parser("list", help="list users")
    listing.set_defaults(func=_cmd_list)

    passwd = sub.add_parser("passwd", help="set a new password")
    passwd.add_argument("email")
    passwd.add_argument("--password-stdin", action="store_true")
    passwd.set_defaults(func=_cmd_passwd)

    remove = sub.add_parser("remove", help="remove a user")
    remove.add_argument("email")
    remove.set_defaults(func=_cmd_remove)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except UsersError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
