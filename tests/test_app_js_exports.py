"""Every name the App export block hands out must actually be declared.

app.js is one `const App = (() => { ... })()` IIFE ending in an object
literal of ~186 shorthand properties. That literal is the single point where
a missing function stops being a local problem: building it throws
ReferenceError, the IIFE never returns, `App` is never assigned, and every
onclick in index.html is dead. The whole UI goes down -- not just the feature.

That is not hypothetical. A slice edit bounded by the marker "\n  function "
walked straight past `async function setExpectedArrival` (async, so the
marker did not match its line) and deleted it. Syntax stayed valid, so
`node --check` passed; the file only failed at runtime, and the symptom was
"the sidebar is no longer working, I can't navigate anywhere" -- miles from
the presales code that was edited.

A static check is enough here: shorthand properties are bare identifiers, so
each one needs a declaration somewhere in the file.
"""
import pathlib
import re

APP_JS = pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
SRC = APP_JS.read_text(encoding="utf-8")


def _export_names():
    """The identifiers listed in the final `return { ... };` of the IIFE."""
    m = re.search(r"\n  return \{\n(.*?)\n  \};", SRC, re.DOTALL)
    assert m, "App export block not found -- did the IIFE's return change shape?"
    body = re.sub(r"//[^\n]*", "", m.group(1))          # drop trailing comments
    names = []
    for chunk in body.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        # `foo` (shorthand) or `foo: bar` -- the value is what must exist
        name = chunk.split(":")[-1].strip() if ":" in chunk else chunk
        if re.fullmatch(r"[A-Za-z_$][\w$]*", name):
            names.append(name)
    assert len(names) > 100, f"only parsed {len(names)} exports -- parser is wrong"
    return names


def _declared_names():
    """Anything declared at any depth: function, async function, const/let/var."""
    found = set()
    found.update(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", SRC))
    found.update(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", SRC))
    return found


def test_every_export_is_declared():
    declared = _declared_names()
    missing = [n for n in _export_names() if n not in declared]
    assert not missing, (
        "app.js exports names that are never declared: " + ", ".join(missing) +
        ". Building the export object will throw ReferenceError, App will be "
        "undefined, and every button and nav link in the app stops working."
    )


def test_the_async_export_that_was_lost_is_present():
    """setExpectedArrival specifically -- it is `async`, which is how a
    text-slice edit bounded by 'function ' managed to eat it."""
    assert re.search(r"\basync function setExpectedArrival\s*\(", SRC), (
        "setExpectedArrival is gone again -- the presales arrival-date input "
        "calls it and it is in the App export list."
    )


def test_no_export_is_listed_twice():
    """A duplicate is harmless at runtime but always means a bad merge."""
    names = _export_names()
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"duplicated in the App export block: {', '.join(dupes)}"
