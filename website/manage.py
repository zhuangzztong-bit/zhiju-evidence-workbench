"""Trusted local administration. No HTTP endpoint can grant an operator role."""
import argparse
from getpass import getpass
import os
from pathlib import Path

from .accounts import Accounts

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="知据网站本机管理")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("SITE_DATA_DIR", ROOT / "runtime" / "website")))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("users", help="列出账户与角色，不显示密码或会话")
    for action in ("operator", "customer", "create-operator"):
        sub = commands.add_parser(action)
        sub.add_argument("username", nargs="?")
    args = parser.parse_args()
    accounts = Accounts(args.data_dir / "accounts.sqlite3")
    try:
        if args.command == "users":
            for user in accounts.list_users():
                print(f"{user['username']}\t{user['role']}\t{user['display_name']}")
            return
        username = args.username or input("请输入网站用户名（不是显示名称）：").strip()
        if args.command == "create-operator":
            password = getpass("设置密码（至少 10 个字符，不会显示）：")
            if password != getpass("再输入一次密码："):
                raise ValueError("两次密码不一致，未创建账户。")
            accounts.register(username, password, "网站运营者")
        user = accounts.set_role(username, "customer" if args.command == "customer" else "operator")
        print(f"已设置 {user['username']} 为 {user['role']}。请重新登录网站。")
    except (ValueError, KeyError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
