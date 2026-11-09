import io
import re
from dataclasses import dataclass, asdict
from functools import lru_cache


@dataclass
class FontEle:
    cls :str = ""
    color: str = ""
    size: int = 3

    def __init__(self, string, **attr):
        self.string = string
        for k, v in attr.items():
            self.__setattr__(k, v or getattr(self, k, None))

    def __str__(self):
        _attr = asdict(self)
        for k in ("cls", "color"):
            if not getattr(self, k):
                del _attr[k]
            if k == "cls" and getattr(self, k):
                _attr["class"] = getattr(self, k)
                del _attr[k]
        attr = re.findall(r"'(.*?)': (.*?)[,\}]",
                          str(_attr))  # 看正则group(2),将dict的value为str时的引号带进去了,dict.items()不行
        return f"""<font {" ".join([f"{_[0]}={_[1]}" for _ in attr])}>{self.string}</font>"""


def font_color(string, **attr):
    return str(FontEle(string, **attr))


@lru_cache(maxsize=1)
def _ansi_console():
    # rich 故意只在这里导入：它在启动关键路径上要付约百毫秒（冷启动 1.6s）的磁盘读，
    # 而 ANSI→HTML 只在真正要渲染带色日志行时才用到。
    from rich.ansi import AnsiDecoder
    from rich.console import Console
    return AnsiDecoder(), Console(
        file=io.StringIO(), record=True, width=4096, legacy_windows=False, no_color=False
    )


def ansi_to_html(line: str) -> str:
    """终端 ANSI 色彩行转内联样式 HTML，供 TextBrowser 渲染，转义符不再以乱码形式残留"""
    decoder, console = _ansi_console()
    console.print(decoder.decode_line(line), end="", crop=False)
    return console.export_html(inline_styles=True, code_format="{code}", clear=True)
