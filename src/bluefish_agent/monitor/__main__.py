import sys
import webview
from .desktop import Panel, page


def main():
    webview.create_window(
        "蓝色大肥鱼 · 任务中心",
        html=page(sys.argv[1] if len(sys.argv) > 1 else "qq"),
        js_api=Panel(),
        width=1240,
        height=820,
        min_size=(920, 640),
        background_color="#F3F6FA",
    )
    webview.start(gui="edgechromium", private_mode=True)


if __name__ == "__main__":
    main()
