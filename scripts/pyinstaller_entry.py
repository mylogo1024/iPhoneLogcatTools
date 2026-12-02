"""PyInstaller 入口：把包内的相对导入转成可执行脚本入口。"""

from app.main import main

if __name__ == "__main__":
    raise SystemExit(main())
