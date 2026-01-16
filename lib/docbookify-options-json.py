# Reads a raw options.xml file from standard input, converts any Markdown values
# into DocBook markup, and writes back the resulting XML to standard output.

import collections
import json
import re
import sys
from enum import Enum
from io import StringIO
from typing import Any, Dict, List
from xml.sax.saxutils import escape, quoteattr

import mistune.renderers.html
from asciidoc.api import AsciiDocAPI
from mistune import create_markdown

JSON = Dict[str, Any]


class Key:

    def __init__(self, path: List[str]):
        self.path = path

    def __hash__(self):
        result = 0
        for id in self.path:
            result ^= hash(id)
        return result

    def __eq__(self, other):
        return type(self) is type(other) and self.path == other.path


# pivot a dict of options keyed by their display name to a dict keyed by their path
def pivot(options: List[JSON]) -> Dict[Key, JSON]:
    result: Dict[Key, JSON] = dict()
    for opt in options:
        result[Key(opt["loc"])] = opt
    return result


# pivot back to indexed-by-full-name
# like the docbook build we'll just fail if multiple options with differing locs
# render to the same option name.
def unpivot(options: Dict[Key, JSON]) -> List[JSON]:
    result: Dict[str, Dict] = dict()
    for opt in options.values():
        name = opt["name"]
        if name in result:
            raise RuntimeError(
                "multiple options with colliding ids found",
                name,
                result[name]["loc"],
                opt["loc"],
            )
        result[name] = opt
    return result.values()


admonitions = {".warning": "warning", ".important": "important", ".note": "note"}

# Allowed child elements for the DocBook listitem element. See
# https://tdg.docbook.org/tdg/5.1/listitem.html
ALLOWED_LISTITEM_CHILD = re.compile(
    "<(?:address|anchor|annotation|bibliolist|blockquote|bridgehead|calloutlist|caution|classsynopsis|cmdsynopsis|constraintdef|constructorsynopsis|destructorsynopsis|epigraph|equation|example|fieldsynopsis|figure|formalpara|funcsynopsis|glosslist|important|indexterm|indexterm|indexterm|informalequation|informalexample|informalfigure|informaltable|informaltable|itemizedlist|literallayout|mediaobject|methodsynopsis|msgset|note|orderedlist|para|procedure|productionset|programlisting|programlistingco|qandaset|remark|revhistory|screen|screenco|screenshot|segmentedlist|sidebar|simpara|simplelist|synopsis|table|table|task|tip|variablelist|warning)[> ]"
)


class Renderer(mistune.renderers.html.HTMLRenderer):

    def text(self, text):
        return escape(text or '')

    def paragraph(self, text):
        return f"<simpara>{text}</simpara>\n"

    def newline(self):
        return "<literallayout>\n</literallayout>"

    def codespan(self, text):
        return f"<literal>{escape(text or '')}</literal>"

    def block_code(self, text, info=None):
        info = f" language={quoteattr(info)}" if info is not None else ""
        return f"<programlisting{info}>\n{escape(text)}</programlisting>"

    def link(self, text, url, title=None):
        tag = "link"
        if url[0:1] == "#":
            if text == "":
                tag = "xref"
            attr = "linkend"
            link = quoteattr(url[1:])
        else:
            # try to faithfully reproduce links that were of the form <link href="..."/>
            # in docbook format
            if text == url:
                text = ""
            attr = "xlink:href"
            link = quoteattr(url)
        return f"<{tag} {attr}={link}>{text}</{tag}>"

    def list(self, text, ordered, start=None, **kwargs):
        if ordered:
            raise NotImplementedError("ordered lists not supported yet")
        return f"<itemizedlist>\n{text}\n</itemizedlist>"

    def list_item(self, text, **kwargs):
        # If the list item does not contain an allowed element then wrap it in a
        # paragraph.
        if not ALLOWED_LISTITEM_CHILD.match(text):
            return f"<listitem><para>{text}</para></listitem>\n"
        else:
            return f"<listitem>{text}</listitem>\n"

    def block_text(self, text):
        return text

    def emphasis(self, text):
        return f"<emphasis>{text}</emphasis>"

    def strong(self, text):
        return f'<emphasis role="strong">{text}</emphasis>'

    def admonition(self, text, kind):
        if kind not in admonitions:
            raise NotImplementedError(f"admonition {kind} not supported yet")
        tag = admonitions[kind]
        # we don't keep whitespace here because usually we'll contain only
        # a single paragraph and the original docbook string is no longer
        # available to restore the trailer.
        return f"<{tag}><para>{text.rstrip()}</para></{tag}>"

    def block_quote(self, text):
        return f"<blockquote><para>{text}</para></blockquote>"

    def command(self, text):
        return f"<command>{escape(text or '')}</command>"

    def option(self, text):
        return f"<option>{escape(text or '')}</option>"

    def file(self, text):
        return f"<filename>{escape(text or '')}</filename>"

    def var(self, text):
        return f"<varname>{escape(text or '')}</varname>"

    def env(self, text):
        return f"<envar>{escape(text or '')}</envar>"

    def manpage(self, page, section):
        title = f"<refentrytitle>{escape(page)}</refentrytitle>"
        vol = f"<manvolnum>{escape(section)}</manvolnum>"
        return f"<citerefentry>{title}{vol}</citerefentry>"


def plugin_command(md):
    COMMAND_PATTERN = r"\{command\}`(.*?)`"

    def parse(inline, m, state):
        state.append_token({"type": "command", "raw": m.group(1)})
        return m.end()

    md.inline.register("command", COMMAND_PATTERN, parse, before="emphasis")


def plugin_file(md):
    FILE_PATTERN = r"\{file\}`(.*?)`"

    def parse(inline, m, state):
        state.append_token({"type": "file", "raw": m.group(1)})
        return m.end()

    md.inline.register("file", FILE_PATTERN, parse, before="emphasis")


def plugin_var(md):
    VAR_PATTERN = r"\{var\}`(.*?)`"

    def parse(inline, m, state):
        state.append_token({"type": "var", "raw": m.group(1)})
        return m.end()

    md.inline.register("var", VAR_PATTERN, parse, before="emphasis")


def plugin_env(md):
    ENV_PATTERN = r"\{env\}`(.*?)`"

    def parse(inline, m, state):
        state.append_token({"type": "env", "raw": m.group(1)})
        return m.end()

    md.inline.register("env", ENV_PATTERN, parse, before="emphasis")


def plugin_option(md):
    OPTION_PATTERN = r"\{option\}`(.*?)`"

    def parse(inline, m, state):
        state.append_token({"type": "option", "raw": m.group(1)})
        return m.end()

    md.inline.register("option", OPTION_PATTERN, parse, before="emphasis")


def plugin_manpage(md):
    MANPAGE_PATTERN = r"\{manpage\}`(.*?)\((.+?)\)`"

    def parse(inline, m, state):
        state.append_token({"type": "manpage", "page": m.group(1), "section": m.group(2)})
        return m.end()

    md.inline.register("manpage", MANPAGE_PATTERN, parse, before="emphasis")


def plugin_admonition(md):
    ADMONITION_PATTERN = re.compile(
        r"^::: \{([^\n]*?)\}\n(.*?)^:::$\n*", flags=re.MULTILINE | re.DOTALL
    )

    def parse(block, m, state):
        children = block.parse(m.group(2))
        token = {
            "type": "admonition",
            "children": children,
            "params": [m.group(1)],
        }
        state.append_token(token)
        return m.end()

    md.block.register("admonition", ADMONITION_PATTERN, parse)


# Converts option documentation texts such that it contains only plain DocBook
# markup. Specifically, this will expand Markdown and AsciiDoc texts.
def convertOptions(options: List[JSON]) -> List[JSON]:
    md = create_markdown(
        renderer=Renderer(),
        plugins=[
            plugin_command,
            plugin_file,
            plugin_var,
            plugin_env,
            plugin_option,
            plugin_manpage,
            plugin_admonition,
        ],
    )
    adoc = AsciiDocAPI()
    adoc.options("--no-header-footer")

    def convertMarkdown(path: str, text: str) -> str:
        try:
            rendered = md(text)
            # keep trailing spaces so we can diff the generated XML to check for conversion bugs.
            return rendered.rstrip() + text[len(text.rstrip()) :]
        except:
            print(f"error in {path}")
            raise

    def convertAsciiDoc(path: str, text: str) -> str:
        try:
            infile = StringIO(text)
            outfile = StringIO()
            adoc.execute(infile, outfile, backend="docbook5")
            rendered = outfile.getvalue()
            # keep trailing spaces so we can diff the generated XML to check for conversion bugs.
            return rendered.rstrip() + text[len(text.rstrip()) :]
        except:
            print(f"error in {path}")
            raise

    # Removes a wrapping <simpara> element, if one exists. This is useful, e.g.,
    # when converted Markdown text needs to be embedded in context that
    # disallows <simpara>.
    def unwrapSimpara(s: str) -> str:
        return s.removeprefix("<simpara>").removesuffix("</simpara>")

    def optionIs(option: Dict[str, Any], key: str, typ: str) -> bool:
        if key not in option:
            return False
        if type(option[key]) != dict:
            return False
        if "_type" not in option[key]:
            return False
        return option[key]["_type"] == typ

    def optionIsRawText(option: Dict[str, Any], key: str) -> bool:
        return key in option and type(option[key]) == str

    for option in options:
        name = option["name"]
        try:
            # Handle the `description` field.
            if optionIs(option, "description", "mdDoc"):
                option["description"] = convertMarkdown(
                    name, option["description"]["text"]
                )
            elif optionIs(option, "description", "asciiDoc"):
                option["description"] = convertAsciiDoc(
                    name, option["description"]["text"]
                )
            elif optionIsRawText(option, "description") and name == "_module.args":
                # Special case for Nixpkgs' _module.args, which is Markdown even
                # without marking it as such.
                option["description"] = convertMarkdown(name, option["description"])
            elif optionIsRawText(option, "description"):
                # Wrap a plain DocBook description inside a <para> element to
                # maintain backwards compatibility. Basically, this prevents
                # errors when a user uses the `</para><para>` idiom to create
                # paragraph breaks.
                docbook = option["description"].rstrip()
                option["description"] = f"<para>{docbook}</para>"

            # Handle the `example` field.
            if optionIs(option, "example", "literalMD"):
                docbook = convertMarkdown(name, option["example"]["text"])
                option["example"] = {
                    "_type": "literalDocBook",
                    "text": unwrapSimpara(docbook),
                }
            elif optionIs(option, "example", "literalAsciiDoc"):
                docbook = unwrapSimpara(
                    convertAsciiDoc(name, option["example"]["text"])
                )
                option["example"] = {
                    "_type": "literalDocBook",
                    "text": unwrapSimpara(docbook),
                }

            # Handle the `default` field.
            if optionIs(option, "default", "literalMD"):
                docbook = convertMarkdown(name, option["default"]["text"])
                option["default"] = {
                    "_type": "literalDocBook",
                    "text": unwrapSimpara(docbook),
                }
            elif optionIs(option, "default", "literalAsciiDoc"):
                docbook = unwrapSimpara(
                    convertAsciiDoc(name, option["default"]["text"])
                )
                option["default"] = {
                    "_type": "literalDocBook",
                    "text": unwrapSimpara(docbook),
                }
        except Exception as e:
            raise e
            # raise Exception(f"Failed to render option {name}: {str(e)}")

    return options


def docbookify_options_json():
    options = pivot(json.load(open(sys.argv[1], "r")))
    overrides = pivot(json.load(open(sys.argv[2], "r")))

    # merge both descriptions
    for k, v in overrides.items():
        cur = options.setdefault(k, v).value
        for ok, ov in v.value.items():
            if ok == "declarations":
                decls = cur[ok]
                for d in ov:
                    if d not in decls:
                        decls += [d]
            elif ok == "type":
                # ignore types of placeholder options
                if ov != "_unspecified" or cur[ok] == "_unspecified":
                    cur[ok] = ov
            elif ov is not None or cur.get(ok, None) is None:
                cur[ok] = ov

    # don't output \u escape sequences for compatibility with Nix 2.3
    json.dump(list(convertOptions(unpivot(options))), fp=sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    docbookify_options_json()
