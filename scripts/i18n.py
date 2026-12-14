"""Translations without GNU gettext (works the same on Windows, Linux and in CI).

    python scripts/i18n.py extract   find translatable strings, update locale/<lang>/LC_MESSAGES/django.po
    python scripts/i18n.py compile   build the .mo files Django reads
    python scripts/i18n.py check     fail when a string has no translation (CI)

Templates are read with Django's own templatize(), the same code makemessages uses, so
{% translate %}, {% blocktranslate trimmed with x=y %}, plurals and contexts give the same msgids.
Python files: _(), gettext(), gettext_lazy(), ngettext(), pgettext() and their _lazy forms.
"""

import ast
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from babel.messages.catalog import Catalog
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po, write_po

BASE = Path(__file__).resolve().parent.parent
LOCALE_DIR = BASE / "locale"
LANGUAGES = ["bn"]
TEMPLATE_DIRS = [BASE / "templates"]
PYTHON_DIRS = [BASE / "apps", BASE / "config"]
SKIP_PARTS = {"migrations", "__pycache__", "tests"}

# name -> (index of msgid, index of plural or None, index of context or None)
FUNCTIONS = {
    "_": (0, None, None),
    "gettext": (0, None, None),
    "gettext_lazy": (0, None, None),
    "gettext_noop": (0, None, None),
    "N_": (0, None, None),  # gettext_noop imported as N_
    "ngettext": (0, 1, None),
    "ngettext_lazy": (0, 1, None),
    "pgettext": (1, None, 0),
    "pgettext_lazy": (1, None, 0),
    "npgettext": (1, 2, 0),
    "npgettext_lazy": (1, 2, 0),
}


_STRING = re.compile(
    r"""[rRuU]?(?:'{3}.*?'{3}|"{3}.*?"{3}|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")""", re.DOTALL
)
_SKIP = re.compile(r"\s*")


def _calls_in_template_code(code: str):
    """Calls in the gettext(...) code that Django's templatize() writes for a template."""
    names = "|".join(sorted(FUNCTIONS, key=len, reverse=True))
    for match in re.finditer(rf"(?<![\w.])({names})\(", code):
        args, current, pos = [], [], match.end()
        while True:
            pos = _SKIP.match(code, pos).end()
            literal = _STRING.match(code, pos)
            if literal:
                current.append(ast.literal_eval(literal.group(0)))
                pos = literal.end()
            elif code.startswith((",", ")"), pos):
                args.append("".join(current) if current else None)
                current = []
                if code[pos] == ")":
                    break
                pos += 1
            else:
                args.append(None)  # not a literal: cannot be extracted
                break
        yield code.count("\n", 0, match.start()) + 1, match.group(1), args


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _calls_in_python(code: str):
    for node in ast.walk(ast.parse(code)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if name not in FUNCTIONS:
            continue
        args = [_literal(a) for a in node.args]
        yield node.lineno, name, args


def _messages(calls, origin: str):
    for line, name, args in calls:
        msg_i, plural_i, ctx_i = FUNCTIONS[name]
        if len(args) <= msg_i or not args[msg_i]:
            continue
        msgid = args[msg_i]
        if plural_i is not None:
            if len(args) <= plural_i or args[plural_i] is None:
                continue
            msgid = (msgid, args[plural_i])
        context = args[ctx_i] if ctx_i is not None and len(args) > ctx_i else None
        yield msgid, context, (origin, line)


def _files(dirs, suffixes):
    for folder in dirs:
        for path in sorted(folder.rglob("*")):
            if path.suffix in suffixes and not SKIP_PARTS.intersection(path.parts):
                yield path


def build_template_catalog() -> Catalog:
    from django.utils.translation.template import templatize

    catalog = Catalog(project="Omnichannel CRM", charset="utf-8", fuzzy=False)
    for path in _files(TEMPLATE_DIRS, {".html", ".txt"}):
        rel = path.relative_to(BASE).as_posix()
        code = templatize(path.read_text(encoding="utf-8"), origin=rel)
        for msgid, context, location in _messages(_calls_in_template_code(code), rel):
            catalog.add(msgid, locations=[location], context=context, flags=_flags(msgid))
    for path in _files(PYTHON_DIRS, {".py"}):
        rel = path.relative_to(BASE).as_posix()
        calls = _calls_in_python(path.read_text(encoding="utf-8"))
        for msgid, context, location in _messages(calls, rel):
            catalog.add(msgid, locations=[location], context=context, flags=_flags(msgid))
    return catalog


def _flags(msgid):
    text = msgid[0] if isinstance(msgid, tuple) else msgid
    return ["python-format"] if "%(" in text or "%s" in text or "%d" in text else []


def po_path(lang: str) -> Path:
    return LOCALE_DIR / lang / "LC_MESSAGES" / "django.po"


def read_catalog(lang: str) -> Catalog:
    path = po_path(lang)
    if not path.exists():
        return Catalog(locale=lang, project="Omnichannel CRM", charset="utf-8", fuzzy=False)
    with path.open("rb") as f:
        return read_po(f, locale=lang)


def write_catalog(lang: str, catalog: Catalog) -> None:
    path = po_path(lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog.revision_date = datetime.now(UTC)
    with path.open("wb") as f:
        write_po(f, catalog, width=100, sort_output=True, ignore_obsolete=True, include_previous=False)


def extract() -> None:
    template = build_template_catalog()
    print(f"{len(template)} strings found")
    for lang in LANGUAGES:
        catalog = read_catalog(lang)
        catalog.update(template, no_fuzzy_matching=True)
        write_catalog(lang, catalog)
        print(f"{lang}: {_missing_count(catalog)} without translation -> {po_path(lang).relative_to(BASE)}")


def _missing(catalog: Catalog):
    for message in catalog:
        if not message.id:
            continue
        strings = message.string if isinstance(message.string, tuple | list) else [message.string]
        if not all(strings) or message.fuzzy:
            yield message


def _missing_count(catalog: Catalog) -> int:
    return sum(1 for _ in _missing(catalog))


def compile_all() -> None:
    for lang in LANGUAGES:
        catalog = read_catalog(lang)
        mo = po_path(lang).with_suffix(".mo")
        with mo.open("wb") as f:
            write_mo(f, catalog)
        print(f"{lang}: compiled {mo.relative_to(BASE)}")


def check() -> int:
    """Fail when the .po is not up to date with the code or has untranslated strings."""
    template = build_template_catalog()
    problems = 0
    for lang in LANGUAGES:
        catalog = read_catalog(lang)
        known = {(m.id, m.context) for m in catalog if m.id}
        new = [m.id for m in template if m.id and (m.id, m.context) not in known]
        missing = [m.id for m in _missing(catalog)]
        for msgid in new:
            print(f"{lang}: not extracted yet: {msgid!r}")
        for msgid in missing:
            print(f"{lang}: no translation: {msgid!r}")
        problems += len(new) + len(missing)
    if problems:
        print("Run: python scripts/i18n.py extract, translate the new strings, then compile.")
    return 1 if problems else 0


def main(argv) -> int:
    sys.path.insert(0, str(BASE))
    import django
    from django.conf import settings

    if not settings.configured:
        settings.configure(USE_I18N=True)
    django.setup()

    command = argv[1] if len(argv) > 1 else ""
    if command == "extract":
        extract()
    elif command == "compile":
        compile_all()
    elif command == "check":
        return check()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
