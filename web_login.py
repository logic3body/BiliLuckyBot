"""本地 Web 扫码登录入口

用法:
    uv run python web_login.py
    uv run python web_login.py --port 8765 --no-browser
"""

from bilibili_lottery.web_login import main

if __name__ == "__main__":
    raise SystemExit(main())
