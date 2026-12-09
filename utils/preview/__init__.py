import html as html_mod
import json
import tempfile
from utils import ori_path, temp_p, conf, bs_theme
from utils.i18n import export_web_catalog, get_language, t
from utils.preview.el import El


class TF(str):
    def __new__(cls, string):
        return super().__new__(cls, string)


format_path = ori_path.joinpath("GUI/src/preview_format")


def _load_preview_template(template_name: str) -> str:
    return format_path.joinpath(template_name).read_text(encoding="utf-8")


def _render_preview_template(template_name: str, replacements: dict[str, str]) -> str:
    html = _load_preview_template(template_name)
    for key, value in replacements.items():
        html = html.replace(key, value)
    return html


_WEB_I18N_RUNTIME = (
    "(function(){"
    "var c=window.__CGS_I18N__||{};"
    "var t=function(s){var r=c[s]||s;"
    "for(var i=1;i<arguments.length;i++){r=r.replace('%s',String(arguments[i]));}"
    "return r;};"
    "var hydrate=function(){"
    "document.querySelectorAll('[data-i18n]').forEach(function(e){"
    "var k=e.getAttribute('data-i18n');if(k)e.textContent=t(k);"
    "});"
    "document.querySelectorAll('[data-i18n-placeholder]').forEach(function(e){"
    "var k=e.getAttribute('data-i18n-placeholder');if(k)e.setAttribute('placeholder',t(k));"
    "});"
    "document.querySelectorAll('[data-i18n-title]').forEach(function(e){"
    "var k=e.getAttribute('data-i18n-title');if(k)e.setAttribute('title',t(k));"
    "});"
    "document.querySelectorAll('[data-i18n-alt]').forEach(function(e){"
    "var k=e.getAttribute('data-i18n-alt');if(k)e.setAttribute('alt',t(k));"
    "});"
    "document.querySelectorAll('[data-i18n-empty-label]').forEach(function(e){"
    "var k=e.getAttribute('data-i18n-empty-label');if(k)e.setAttribute('data-empty-label',t(k));"
    "});"
    "};"
    "window.CgsI18n={t:t,hydrate:hydrate};"
    "if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',hydrate,{once:true});}"
    "else{hydrate();}"
    "})();"
)


def inject_preview_i18n(html_text: str) -> str:
    data = json.dumps(export_web_catalog("WebPreview"), ensure_ascii=False).replace("</", "<\\/")
    script = f"<script>window.__CGS_I18N__ = {data};{_WEB_I18N_RUNTIME}</script>"
    return html_text.replace("</head>", f"{script}\n</head>", 1)


def _write_preview_temp_html(html: str, *, prefix: str = "tmp") -> TF:
    temp_p.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=prefix,suffix=".html",
        delete=False,dir=temp_p,
    ) as tf:
        tf.write(html.encode("utf-8"))
        return TF(str(tf.name))


class TmpFormatHtml:
    @classmethod
    def created_temp_html(cls, flag, **kw):
        return getattr(cls, f"to_{flag}")(**kw)

    @classmethod
    def to_publish(cls, **kw):
        # publish_candidates 是列表而非 HTML 字面占位，单独序列化注入；
        # 用 split/join 而非 str.replace，避免 URL 里的 $ 在替换串里被特殊解释。
        candidates = kw.pop("publish_candidates", ())
        replacements = {
            "__html_lang__": "zh-CN" if get_language() == "zh_CN" else "en",
            **{k: w for k, w in kw.items()},
        }
        html = _render_preview_template("pubilsh_helper.html", replacements)
        html = inject_preview_i18n(html)
        candidates_json = json.dumps([str(url) for url in candidates], ensure_ascii=False)
        html = candidates_json.join(html.split("__publish_candidates_json__"))
        return _write_preview_temp_html(html, prefix="publish")


class PreviewHtml:
    def __init__(self, url=None, binfos=None, custom_style=None):
        self.contents = []
        self.el = El(custom_style)
        self.binfos = binfos or []
        self.url = url

    def add(self, book):
        self.contents.append(self.el.create_from_book(book))

    def duel_contents(self):
        for book in self.binfos:
            self.add(book)

    @property
    def created_temp_html(self):
        _content = "\n".join(self.contents)
        if self.url:
            _content += f'\n<div class="preview-inline-note"><p>{html_mod.escape(t("检查当前页数", context="WebPreview"))}</p><p>{self.url}</p></div>'
        html = _render_preview_template("index.html",{"{bs_theme}": bs_theme(),"{body}": _content})
        html = inject_preview_i18n(html)
        return _write_preview_temp_html(html)


class PreviewByFixHtml:
    @classmethod
    def created_temp_html(cls, header_html="", upper_html="", lower_html=""):
        html = _render_preview_template("fix.html", {
            "{bs_theme}": bs_theme(),
        })
        html = inject_preview_i18n(html)
        if header_html:
            html = html.replace('<div id="fixHeader" class="fix-preview-header"></div>',
                f'<div id="fixHeader" class="fix-preview-header">{header_html}</div>')
        html = html.replace("{upper_body}", upper_html)
        html = html.replace("{lower_body}", lower_html)
        return _write_preview_temp_html(html, prefix="tmpFix")


class PreviewByClipHtml:
    @classmethod
    def created_temp_html(cls, url_regex, match_num):
        import html as html_mod
        safe_regex = html_mod.escape(url_regex)
        header = f'''<script>window.CLIP_MAX_TASKS={int(match_num)};</script><section class="preview-clip-header">
<div class="preview-clip-copy">
    <p class="preview-clip-label">Current Regex</p>
    <h2 class="preview-clip-title">{safe_regex}</h2>
</div>
<div class="preview-clip-status">
    <p class="preview-clip-count">Match Tasks-num <span>{int(match_num)}</span></p>
    <div class="preview-clip-progress" role="progressbar" aria-label="Clip task progress" aria-valuenow="0" aria-valuemin="0" aria-valuemax="100">
        <div id="progress-bar" class="preview-clip-progress__bar" style="width:0"></div>
    </div>
</div>
</section>'''
        return PreviewByFixHtml.created_temp_html(header_html=header)
