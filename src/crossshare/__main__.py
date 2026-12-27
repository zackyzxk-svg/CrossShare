"""入口: 不带参数启动图形界面, 带子命令 (serve/discover/ls/get/send) 时走命令行。"""
import sys


def run():
    # macOS 从 Finder 启动打包后的 .app 时可能带 -psn_xxx 参数, 忽略掉
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    if args:
        from .cli import main
        main(args)
    else:
        from .desktop.app import main
        main()


if __name__ == "__main__":
    run()
