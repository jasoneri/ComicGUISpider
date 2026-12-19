#!/usr/bin/python
# -*- coding: utf-8 -*-
from markdown_it import MarkdownIt
from utils import ori_path

with open(ori_path.joinpath("GUI/src/preview_format/github_format.html"), 'r', encoding='utf-8') as f:
    github_markdown_format = f.read()


class MarkdownConverter:
    github_markdown_format = github_markdown_format
    md = MarkdownIt("commonmark", {"html": True, "breaks": True}).enable(
        ["table", "strikethrough"]
    )

    @classmethod
    def convert_html(cls, md_content):
        html_body = cls.md.render(md_content)
        full_html = cls.github_markdown_format.replace('{content}', html_body)
        return full_html

    @classmethod
    def transfer_markdown(cls, _in, _out):
        with open(_in, 'r', encoding='utf-8') as f:
            _md_content = f.read()
        _html = cls.convert_html(_md_content)
        with open(_out, 'w', encoding='utf-8') as f:
            f.write(_html)


class MdHtml(str):
    def cdn_replace(self, author, repo, branch):
        return MdHtml(self.replace("raw.githubusercontent.com", "cdn.jsdmirror.com/gh")
                .replace(f"{author}/{repo}/{branch}", f"{author}/{repo}@{branch}"))

    @property
    def details_formatter(self):
        # before MarkdownConverter.convert_html()
        return MdHtml(self.replace("<details>", '<details markdown="1">'))
