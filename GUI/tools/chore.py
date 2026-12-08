from copy import deepcopy

from GUI.core.timer import safe_single_shot
from PySide6.QtWidgets import QApplication

from utils import curr_os, ori_path
from utils.i18n import t


class CopyUnfinished:
    copy_delay = 150 if curr_os != "macOS" else 300
    copied = 0
    
    def __init__(self, tasks):
        self.tasks = deepcopy(tasks)
        self.length = len(self.tasks)

    def to_clip(self):
        def copy_to_clipboard(text):
            QApplication.clipboard().setText(text)
        for i, task in enumerate(self.tasks):
            safe_single_shot(self.copy_delay * (i + 1), 
                lambda t=task.title_url: copy_to_clipboard(t))


class TextUtils:
    @staticmethod
    def description():
        return r"""<style>* {margin: 1px;padding: 1px;}</style><div>
    <div>
        <p><font class="theme-tip">%s</font></p>
        <p><font class="theme-tip">%s</font></p>
        <hr><p></p>
    </div></div>
    """ % (t('1、首次使用点击<img src="%s" height="25" style="background-color: rgb(0, 255, 255);border-radius: 7px;">按钮，看配置窗口左下的`使用手册`',
             rf'file:///{ori_path.joinpath("assets/config_icon.png")}'),
           t("2、使用出现问题时先查阅 <a href='https://cgs.101114105.xyz/faq/'>📖FAQ/额外说明</a> 文档排查"))
