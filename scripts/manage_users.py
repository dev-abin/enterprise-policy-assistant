"""Add, remove, or list the people who can sign in."""

import argparse
import getpass
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from policy_qa.auth import Users
from policy_qa.config import load_settings
from policy_qa.retrieval import EVERYONE, load_sections

# An ordinary employee and one member of each restricted group.
DEMO_USERS = {"maya": [], "asha": ["hr"], "ravi": ["it"]}
DEMO_FILE = ROOT / ".runtime/demo-users.txt"


def add_demo_users(users):
    """Create the demo users with new passwords and save these for signing in."""
    lines = []
    for name, groups in DEMO_USERS.items():
        password = secrets.token_urlsafe(12)
        users.add(name, password, groups)
        lines.append(f"{name}  {password}  groups: {', '.join([EVERYONE, *groups])}\n")
    DEMO_FILE.parent.mkdir(exist_ok=True)
    DEMO_FILE.write_text("".join(lines), encoding="utf-8")
    print(f"Added {', '.join(DEMO_USERS)}. Their passwords are in {DEMO_FILE}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Add a user, or replace an existing one")
    add.add_argument("name")
    add.add_argument("--groups", nargs="*", default=[])
    commands.add_parser("remove", help="Remove a user").add_argument("name")
    commands.add_parser("list", help="Show the users and their groups")
    commands.add_parser("demo", help="Add three demo users with random passwords")
    args = parser.parse_args()
    users = Users(load_settings().users_file)
    if args.command == "add":
        _, groups, _ = load_sections(ROOT)
        unknown = set(args.groups) - set().union(*groups.values())
        if unknown:
            parser.error(f"No policy uses these groups: {', '.join(sorted(unknown))}")
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat the password: "):
            parser.error("The passwords are different")
        try:
            users.add(args.name, password, args.groups)
        except ValueError as error:
            parser.error(str(error))
        print(f"Saved {args.name}")
    elif args.command == "remove":
        print("Removed" if users.remove(args.name) else "No such user")
    elif args.command == "list":
        for user in users.all():
            print(f"{user.name}: {', '.join([EVERYONE, *user.groups])}")
    else:
        add_demo_users(users)


if __name__ == "__main__":
    main()
