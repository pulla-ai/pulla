"""Set or reset a Pulla account password from the local machine.

    uv run --python 3.11 python -m pulla.server.passwd --data var/pulla admin

The password is read with getpass and never echoed or logged.
"""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path

from pulla.auth import AccountStore


def main(argv=None):
    parser = argparse.ArgumentParser(description="设置或重置 Pulla 账号密码")
    parser.add_argument("name", help="账号名")
    parser.add_argument("--data", default="var/pulla", help="数据目录")
    args = parser.parse_args(argv)
    first = getpass.getpass("新密码（至少 8 位）：")
    second = getpass.getpass("再输一次：")
    if first != second:
        raise SystemExit("两次输入不一致")
    AccountStore(Path(args.data) / "harness.sqlite").set_password(args.name, first)
    print(f"已为「{args.name}」设置新密码。")


if __name__ == "__main__":
    main()
