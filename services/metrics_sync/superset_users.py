"""Superset accounts for the people who read the dashboards, one per person, from a list.

    python superset_users.py users.csv [--passwords FILE]
    (environment: SUPERSET_URL, SUPERSET_ADMIN_PASSWORD)

users.csv (kept out of the repository; superset_users.example.csv shows the format):
    username,first_name,last_name,email,role
with role one of:
    viewer            the six dashboards and their data (Gamma + NYC Viewer)
    analyst_manhattan the same, Manhattan pickups only (row-level rule of superset_sync.py)
    admin             everything (Admin)
A new account gets a random password, appended to --passwords (default
~/superset_passwords.txt, readable by its owner only); it is never printed. An existing
account keeps its password; its name, email and role are updated. An account removed from
the list is deactivated, never deleted (its history stays).
"""

from __future__ import annotations

import argparse
import csv
import os
import secrets
import sys
from pathlib import Path

from superset_sync import VIEWER_ROLE, Superset, ensure_role

ROLES = {
    "viewer": ["Gamma", VIEWER_ROLE],
    "analyst_manhattan": ["Gamma", VIEWER_ROLE, "Analyst Manhattan"],
    "admin": ["Admin"],
}
SERVICE_ACCOUNTS = {"admin", "ai_builder"}  # created elsewhere, never touched here


def read_people(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        people = [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]
    for p in people:
        if p.get("role") not in ROLES:
            raise ValueError(f"{p.get('username')}: role must be one of {', '.join(ROLES)}")
        if not p.get("username") or p["username"] in SERVICE_ACCOUNTS:
            raise ValueError(f"{p.get('username')!r}: missing or reserved username")
    names = [p["username"] for p in people]
    if len(set(names)) != len(names):
        raise ValueError("usernames must be unique")
    return people


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("people", type=Path)
    parser.add_argument("--passwords", type=Path, default=Path.home() / "superset_passwords.txt")
    args = parser.parse_args(argv)

    people = read_people(args.people)
    api = Superset(
        os.environ.get("SUPERSET_URL", "http://superset:8088"),
        os.environ["SUPERSET_ADMIN_PASSWORD"],
    )
    role_ids = {name: ensure_role(api, name) for names in ROLES.values() for name in names}
    created = []
    for p in people:
        body = {
            "active": True,
            "username": p["username"],
            "first_name": p.get("first_name") or p["username"],
            "last_name": p.get("last_name") or "-",
            "email": p.get("email") or f"{p['username']}@example.org",
            "roles": [role_ids[r] for r in ROLES[p["role"]]],
        }
        existing = api.find("security/users", "username", p["username"])
        if existing:
            api.call("PUT", f"/api/v1/security/users/{existing['id']}", json=body)
            print(f"{p['username']}: updated ({p['role']})")
        else:
            password = secrets.token_urlsafe(18)
            api.call("POST", "/api/v1/security/users/", json=body | {"password": password})
            created.append((p["username"], password))
            print(f"{p['username']}: created ({p['role']})")
    listed = {p["username"] for p in people}
    for user in api.call("GET", "/api/v1/security/users/?q=(page_size:100)")["result"]:
        name = user["username"]
        if name not in listed and name not in SERVICE_ACCOUNTS and user.get("active"):
            api.call("PUT", f"/api/v1/security/users/{user['id']}", json={"active": False})
            print(f"{name}: deactivated (not in the list)")
    if created:
        with args.passwords.open("a", encoding="utf-8") as f:
            f.writelines(f"{name} {password}\n" for name, password in created)
        args.passwords.chmod(0o600)
        print(f"{len(created)} new password(s) appended to {args.passwords}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
