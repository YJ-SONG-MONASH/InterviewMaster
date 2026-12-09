import argparse
import sys
from tarfile import TarError

from .models import install_model


def main() -> None:
    parser = argparse.ArgumentParser(prog="InterviewMaster")
    parser.add_argument("--download-model", action="store_true", help="安装并校验本地转写模型")
    parser.add_argument("--floating", action="store_true", help="启动时只显示悬浮球")
    options = parser.parse_args()
    if options.download_model:
        try:
            install_model()
        except (OSError, ValueError, TarError) as error:
            parser.exit(1, f"转写模型安装失败：{error}\n")
        return
    if sys.platform != "win32":
        parser.error("桌面采音功能需要 Windows 10 或 Windows 11。")

    import tkinter as tk

    from .ui import InterviewMaster

    root = tk.Tk()
    if options.floating:
        root.withdraw()
    InterviewMaster(root, with_floating_ball=True)
    root.mainloop()


if __name__ == "__main__":
    main()
