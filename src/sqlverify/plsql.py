"""Reading the text of an Oracle package: its specification and its body, split into their routines.

Oracle's catalog (ALL_PROCEDURES, ALL_ARGUMENTS) says which routines a package makes public and what their
parameters are; it does not hold the text of one routine. This module reads the text that ALL_SOURCE keeps, so that
each routine can be judged by its own body:

- `tokens`: words, quoted names, string literals and signs, with their places in the text; comments are skipped and
  string literals (also Oracle's q'[...]' form) are one token, so nothing inside a literal or a comment is read as
  code;
- `parse_spec`: the declarations of a specification: routines (kind, name, parameter names, the declaration's text)
  and variables (constants are not variables);
- `parse_body`: the routines a body defines at its top level (each with its own text, from FUNCTION or PROCEDURE to
  the END that closes it, nested routines included), the forward declarations, the variables declared at the top
  level, and the text that runs when the package is first used in a session (the initialisers of those declarations
  and the initialisation block).

A block ends at the END that closes its BEGIN; CASE ... END (expressions and statements) is counted, END IF and END
LOOP close nothing that is counted. A text that does not follow this structure is reported as not read
(`BodyModel.problem`), and the caller then treats the whole body as one unit.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

_WORD = re.compile(r"[^\W\d][\w$#]*")  # the letters of any language: prüf_log is an ordinary name
_Q_CLOSE = {"[": "]", "(": ")", "{": "}", "<": ">"}


@dataclass
class Tok:
    v: str  # lower case for a word; the name as written (lower case) for a quoted name; "'" for a literal
    start: int
    end: int
    kind: str = "w"  # w: word, q: quoted name, s: string literal, p: a sign


def tokens(text: str) -> list[Tok]:
    """The tokens of a PL/SQL text, comments skipped."""
    out: list[Tok] = []
    s = text or ""
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch.isspace():
            i += 1
            continue
        if s.startswith("--", i):
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        m = re.match(r"[nN]?[qQ]'(.)", s[i:i + 4])
        if m:
            open_ch = m.group(1)
            close = _Q_CLOSE.get(open_ch, open_ch) + "'"
            j = s.find(close, i + m.end())
            j = n if j < 0 else j + 2
            out.append(Tok("'", i, j, "s"))
            i = j
            continue
        if ch == "'" or (ch in "nN" and s.startswith("'", i + 1)):
            j = i + (2 if ch != "'" else 1)
            while j < n:
                if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            out.append(Tok("'", i, min(j + 1, n), "s"))
            i = j + 1
            continue
        if ch == '"':
            j = s.find('"', i + 1)
            j = n if j < 0 else j
            out.append(Tok(s[i + 1:j].lower(), i, min(j + 1, n), "q"))
            i = j + 1
            continue
        if ch == "$" and i + 1 < n and (s[i + 1].isalpha() or s[i + 1] == "$"):
            # conditional compilation ($IF ... $THEN ... $END, $$PLSQL_UNIT): a sign, never a block's END
            m = re.compile(r"\$\$?[^\W\d][\w$#]*").match(s, i)
            if m:
                out.append(Tok(m.group(0).lower(), i, m.end(), "p"))
                i = m.end()
                continue
        m = _WORD.match(s, i)
        if m:
            out.append(Tok(m.group(0).lower(), i, m.end(), "w"))
            i = m.end()
            continue
        if s.startswith((":=", "=>", ".."), i):
            out.append(Tok(s[i:i + 2], i, i + 2, "p"))
            i += 2
            continue
        out.append(Tok(ch, i, i + 1, "p"))
        i += 1
    return out


def _name(t: Tok) -> bool:
    return t.kind in ("w", "q")


@dataclass
class Routine:
    kind: str  # function or procedure
    name: str  # lower case
    params: list[str]  # parameter names, lower case, in order
    text: str  # the routine's own text, as written
    start: int = 0
    end: int = 0
    forward: bool = False  # a declaration without a body (in a specification, or a forward declaration)


@dataclass
class SpecModel:
    routines: list[Routine] = field(default_factory=list)
    variables: list[str] = field(default_factory=list)
    decl_text: str = ""  # the declarations that are not routines (their initialisers run on first use)
    problem: str = ""  # what could not be read, the first problem first ('' when the whole text was read)
    complete: bool = True  # False when the reading stopped before the end (later declarations unread)


@dataclass
class BodyModel:
    routines: list[Routine] = field(default_factory=list)  # defined at the top level (forward declarations apart)
    forwards: list[Routine] = field(default_factory=list)
    variables: list[str] = field(default_factory=list)
    init_text: str = ""  # declarations' initialisers and the initialisation block: what runs on first use
    has_init_block: bool = False
    problem: str = ""


class _Unread(Exception):
    pass


class _Reader:
    def __init__(self, text: str):
        self.text = text or ""
        self.t = tokens(self.text)

    def at(self, i: int) -> str:
        return self.t[i].v if 0 <= i < len(self.t) and self.t[i].kind in ("w", "p") else ""

    def header_end(self, i: int) -> int:
        """The index of the IS or AS that ends a package's header (after PACKAGE [BODY] name)."""
        while i < len(self.t):
            if self.t[i].kind == "w" and self.t[i].v in ("is", "as"):
                return i
            i += 1
        raise _Unread("no IS or AS after the package's name")

    def skip_directive(self, i: int) -> int:
        """i at a token of conditional compilation that stands between declarations ($IF cond $THEN, $ELSIF cond
        $THEN, $ELSE, $END, $ERROR ... $END): the index after it, so that the declarations of every branch are read
        as declarations (and none swallows the routine after it). i itself when it is no such token."""
        v = self.t[i].v if i < len(self.t) and self.t[i].kind == "p" else ""
        if v in ("$if", "$elsif"):
            j = next((k for k in range(i + 1, len(self.t)) if self.t[k].kind == "p" and self.t[k].v == "$then"), None)
            return j + 1 if j is not None else i + 1
        if v == "$error":
            j = next((k for k in range(i + 1, len(self.t)) if self.t[k].kind == "p" and self.t[k].v == "$end"), None)
            return j + 1 if j is not None else i + 1
        if v in ("$then", "$else", "$end"):
            return i + 1
        return i

    def statement_end(self, i: int) -> int:
        """The index of the ';' that ends the declaration or statement starting at i (parentheses and CASE ... END
        counted)."""
        depth, case = 0, 0
        while i < len(self.t):
            v = self.at(i)
            if v == "(":
                depth += 1
            elif v == ")":
                depth -= 1
            elif v == "case":
                case += 1
            elif v == "end" and case > 0:
                case -= 1
            elif v == ";" and depth <= 0 and case == 0:
                return i
            i += 1
        raise _Unread("a declaration is not closed by ';'")

    def block_end(self, i: int) -> int:
        """i at BEGIN: the index of the ';' after the END that closes it (or of that END when no ';' follows).

        Every construct closed by END is kept on a stack (BEGIN, CASE, IF, LOOP), so that an END closes the construct
        opened last: END IF, END LOOP and END CASE close their own; a plain END closes a CASE expression or a block.
        An END that closes a CASE expression may be followed by LOOP or IF opening another construct
        (`FOR i IN 1 .. CASE WHEN b THEN 8 ELSE 7 END LOOP`): read as END LOOP, it left the CASE open."""
        stack: list[str] = []
        while i < len(self.t):
            v = self.at(i)
            if v in ("begin", "case", "if", "loop"):
                stack.append(v)
            elif v == "end":
                if not stack:
                    break
                nxt, top = self.at(i + 1), stack[-1]
                if top in ("if", "loop", "case") and nxt == top:  # END IF, END LOOP, END CASE
                    stack.pop()
                    i += 2
                    continue
                if top in ("if", "loop"):  # an END that cannot close it: the construct was not closed
                    stack.pop()
                    continue
                stack.pop()  # the END of a CASE expression, or of a block
                if not stack:
                    j = i + 1
                    if j < len(self.t) and _name(self.t[j]) and self.at(j) != ";":
                        j += 1
                    return j if self.at(j) == ";" else j - 1
            i += 1
        raise _Unread("a block is not closed by END")

    def params(self, i: int) -> tuple[list[str], int]:
        """i just after the routine's name: (parameter names, index after the closing parenthesis)."""
        if self.at(i) != "(":
            return [], i
        names, depth, seg_start = [], 0, True
        while i < len(self.t):
            v = self.at(i)
            if v == "(":
                depth += 1
                if depth == 1:
                    seg_start = True
                    i += 1
                    continue
            elif v == ")":
                depth -= 1
                if depth == 0:
                    return names, i + 1
            elif v == "," and depth == 1:
                seg_start = True
                i += 1
                continue
            if seg_start and depth == 1 and _name(self.t[i]):
                names.append(self.t[i].v)
                seg_start = False
            elif seg_start:
                seg_start = False
            i += 1
        raise _Unread("a parameter list is not closed")

    def routine(self, i: int, declaration: bool = False) -> tuple[Routine, int]:
        """i at FUNCTION or PROCEDURE: the routine and the index after it. declaration: in a specification, where a
        routine is only declared (its declaration ends with ';')."""
        kind = self.at(i)
        if i + 1 >= len(self.t) or not _name(self.t[i + 1]):
            raise _Unread("a %s without a name" % kind)
        name = self.t[i + 1].v
        params, j = self.params(i + 2)
        depth = 0
        while j < len(self.t):
            v = self.at(j)
            if v == "(":
                depth += 1
            elif v == ")":
                depth -= 1
            elif depth == 0 and v in ("is", "as", ";"):
                break
            j += 1
        else:
            raise _Unread("the %s %s has no IS, AS or ';'" % (kind, name))
        if declaration and self.at(j) != ";":
            raise _Unread("the declaration of the %s %s in the specification is followed by %s, as a body is; a "
                          "specification declares it with ';' only" % (kind, name, self.at(j).upper()))
        start = self.t[i].start
        if self.at(j) == ";":
            return Routine(kind, name, params, self.text[start:self.t[j].end], start, self.t[j].end, True), j + 1
        j += 1
        if self.at(j) in ("language", "external"):
            k = self.statement_end(j)
            return Routine(kind, name, params, self.text[start:self.t[k].end], start, self.t[k].end), k + 1
        # the declarations of the routine, nested routines among them, up to its own BEGIN
        while j < len(self.t):
            if self.skip_directive(j) != j:
                j = self.skip_directive(j)
                continue
            v = self.at(j)
            if v in ("function", "procedure"):
                _, j = self.routine(j)
                continue
            if v == "begin":
                break
            j = self.statement_end(j) + 1
        else:
            raise _Unread("the %s %s has no BEGIN" % (kind, name))
        k = self.block_end(j)
        return Routine(kind, name, params, self.text[start:self.t[k].end], start, self.t[k].end), k + 1


_NOT_VARIABLE = {"type", "subtype", "cursor", "pragma", "function", "procedure", "begin", "end"}


def _variable(r: _Reader, i: int, k: int) -> str:
    """The variable a declaration (tokens i..k) declares, or ''."""
    if not _name(r.t[i]) or r.at(i) in _NOT_VARIABLE or i + 1 >= k:
        return ""
    if r.t[i + 1].kind == "w" and r.t[i + 1].v in ("constant", "exception"):
        return ""
    return r.t[i].v


def without_defaults(text: str) -> str:
    """The text with the default expressions (`:= expr` or `DEFAULT expr`) of the parameters of its first routine
    header removed: what the routine runs when every parameter is passed, as the verifier always passes them. The
    rest of the text is kept as written."""
    t = tokens(text or "")
    i = next((k for k in range(len(t) - 1) if t[k].kind == "w" and t[k].v in ("function", "procedure")), None)
    if i is None:
        return text or ""
    j = i + 2
    while j < len(t) and t[j].kind == "p" and t[j].v == ".":  # a qualified name: owner.function
        j += 2
    if j >= len(t) or t[j].v != "(" or t[j].kind != "p":
        return text or ""
    cuts, depth, cut = [], 0, None
    for k in range(j, len(t)):
        v, kind_ = t[k].v, t[k].kind
        if kind_ == "p" and v == "(":
            depth += 1
        elif kind_ == "p" and v == ")":
            depth -= 1
            if depth == 0:
                if cut is not None:
                    cuts.append((cut, t[k].start))
                break
        elif depth == 1 and kind_ == "p" and v == ",":
            if cut is not None:
                cuts.append((cut, t[k].start))
                cut = None
        elif depth == 1 and cut is None and ((kind_ == "p" and v == ":=") or (kind_ == "w" and v == "default")):
            cut = t[k].start
    out, last = [], 0
    for a, b in cuts:
        out.append(text[last:a])
        last = b
    return "".join(out) + text[last:]


def wrapped(text: str) -> bool:
    """True for a text Oracle stores wrapped (obfuscated): it cannot be read."""
    return bool(re.search(r"(?im)^\s*(?:create\s+(?:or\s+replace\s+)?(?:(?:editionable|noneditionable)\s+)?)?"
                         r"(?:package(?:\s+body)?|function|procedure|type(?:\s+body)?|trigger)\s+(?:\"[^\"]+\"|[\w$#.])+\s+"
                         r"wrapped\b", text or ""))


def parse_spec(text: str) -> SpecModel:
    """The declarations of a package specification. A routine declared the way a body defines it (with IS or AS:
    such a specification does not compile) is reported as a problem of the specification and read on, as far as the
    text allows, so that the routines it declares can still be listed."""
    out = SpecModel()
    r = _Reader(text)
    decls: list[str] = []
    problems: list[str] = []
    try:
        i = r.header_end(0) + 1
        while i < len(r.t):
            if r.skip_directive(i) != i:
                i = r.skip_directive(i)
                continue
            v = r.at(i)
            if v == "end":
                break
            if v in ("function", "procedure"):
                try:
                    rt, _ = r.routine(i, declaration=True)
                except _Unread as e:
                    problems.append(str(e))
                    try:
                        rt, i = r.routine(i)  # read past it as a body would be read
                    except _Unread:  # not a body either: read on from the next routine declared
                        name = r.t[i + 1].v if i + 1 < len(r.t) and _name(r.t[i + 1]) else ""
                        params, _ = r.params(i + 2) if name else ([], i)
                        j = next((x for x in range(i + 2, len(r.t)) if r.at(x) in ("function", "procedure")),
                                 len(r.t))
                        rt = Routine(v, name, params, r.text[r.t[i].start:r.t[j - 1].end], r.t[i].start,
                                     r.t[j - 1].end)
                        if j == len(r.t):
                            out.complete = False
                        i = j
                    rt.forward = True
                    if rt.name:
                        out.routines.append(rt)
                    continue
                k = r.statement_end(i)
                rt.text = r.text[r.t[i].start:r.t[k].end]
                rt.forward = True
                out.routines.append(rt)
                i = k + 1
                continue
            k = r.statement_end(i)
            var = _variable(r, i, k)
            if var:
                out.variables.append(var)
            decls.append(r.text[r.t[i].start:r.t[k].end])
            i = k + 1
    except _Unread as e:
        problems.append(str(e))
        out.complete = False
    out.problem = "; ".join(problems)
    out.decl_text = "\n".join(decls)
    return out


def parse_body(text: str) -> BodyModel:
    out = BodyModel()
    r = _Reader(text)
    init: list[str] = []
    try:
        i = r.header_end(0) + 1
        while i < len(r.t):
            if r.skip_directive(i) != i:
                i = r.skip_directive(i)
                continue
            v = r.at(i)
            if v == "end":
                break
            if v in ("function", "procedure"):
                rt, i = r.routine(i)
                (out.forwards if rt.forward else out.routines).append(rt)
                continue
            if v == "begin":
                k = r.block_end(i)
                init.append(r.text[r.t[i].start:r.t[k].end])
                out.has_init_block = True
                break
            k = r.statement_end(i)
            var = _variable(r, i, k)
            if var:
                out.variables.append(var)
            init.append(r.text[r.t[i].start:r.t[k].end])
            i = k + 1
    except _Unread as e:
        out.problem = str(e)
    out.init_text = "\n".join(init)
    return out


@dataclass
class Site:
    """A name a text uses: its parts (lower case), the sign or word that follows it ('(' for a call with
    arguments), the database link it is reached through (NAME@LINK), or '', and its arguments, each if it is
    a name alone, else ''."""
    parts: tuple
    next: str = ""
    link: str = ""
    args: tuple = ()


def call_sites(text: str) -> list[Site]:
    """Every name a text uses, in order: ('f',), ('pkg', 'f'), ('owner', 'pkg', 'f'), with what follows it. A name
    preceded by a '.' is part of the name before it, not a name of its own. Comments and literals are skipped."""
    return list(_call_sites(text))


def _arguments(t: list[Tok], j: int) -> tuple:
    out: list[str] = []
    if j + 1 >= len(t) or t[j].v != "(" or t[j].kind != "p" or t[j + 1].v == ")":
        return ()
    depth, start = 0, j + 1
    for k in range(j, len(t)):
        v = t[k].v if t[k].kind == "p" else ""
        depth += (v == "(") - (v == ")")
        if depth == 0 or v == "," and depth == 1:
            if [x.v for x in t[start:start + 2]] in (["lob_loc", "=>"], ["dest_lob", "=>"]):
                start += 2
            out.append(t[start].v if k == start + 1 and _name(t[start]) else "")
            start = k + 1
        if depth == 0:
            break
    return tuple(out)


@functools.lru_cache(maxsize=2048)  # a text is asked for by several rules
def _call_sites(text: str) -> tuple[Site, ...]:
    t = tokens(text)
    out: list[Site] = []
    i = 0
    while i < len(t):
        if not _name(t[i]) or (i > 0 and t[i - 1].v == "." and t[i - 1].kind == "p"):
            i += 1
            continue
        parts = [t[i].v]
        j = i + 1
        while j + 1 < len(t) and t[j].v == "." and t[j].kind == "p" and _name(t[j + 1]):
            parts.append(t[j + 1].v)
            j += 2
        link = ""
        if j + 1 < len(t) and t[j].v == "@" and t[j].kind == "p" and _name(t[j + 1]):
            link = t[j + 1].v
            j += 2
            while j + 1 < len(t) and t[j].v == "." and t[j].kind == "p" and _name(t[j + 1]):
                link += "." + t[j + 1].v  # a link name with a domain: name@link.example.com
                j += 2
        out.append(Site(tuple(parts), t[j].v if j < len(t) else "", link, _arguments(t, j) if len(parts) > 1 else ()))
        i = j
    return tuple(out)


def calls_in(text: str) -> list[tuple[str, ...]]:
    """The names a text calls or reads, as tuples of lower-case parts: ('f',), ('pkg', 'f'), ('owner', 'pkg', 'f').
    A name preceded by a '.' is part of the name before it, not a name of its own."""
    return [s.parts for s in call_sites(text)]


def assigned(text: str) -> set[str]:
    """Names a text assigns to with ':=' (a variable, or pkg.variable as 'pkg.variable')."""
    t = tokens(text)
    out = set()
    for i, x in enumerate(t):
        if x.v == ":=" and x.kind == "p" and i > 0 and _name(t[i - 1]):
            name = t[i - 1].v
            if i > 2 and t[i - 2].v == "." and _name(t[i - 3]):
                name = t[i - 3].v + "." + name
            out.add(name)
    return out


# ---------------------------------------------------------------- constants of a package, read as literals

_CONST_VALUE = re.compile(r"(?is)^\s*(?:(?P<str>[nN]?'(?:[^']|'')*')"
                          r"|(?P<num>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
                          r"|(?:date|timestamp)\s+(?P<dt>'[^']*'))\s*$")


def constants(text: str) -> dict[str, str]:
    """The constants a text of declarations declares whose value is one literal (`name CONSTANT type := 'W';`, a
    number, or DATE '2021-01-01' / TIMESTAMP '...', given as the quoted text): lower-case name -> the literal as SQL
    text. A constant whose value is an expression (`c CONSTANT NUMBER := 2 * x;`) is not one."""
    t = tokens(text)
    out: dict[str, str] = {}
    i = 0
    while i + 1 < len(t):
        if _name(t[i]) and t[i + 1].kind == "w" and t[i + 1].v == "constant" and \
                (i == 0 or t[i - 1].v == ";" or t[i - 1].kind == "p" and t[i - 1].v.startswith("$")
                 or t[i - 1].v in ("is", "as")):
            depth, j = 0, i + 2
            assign = None
            while j < len(t) and not (t[j].kind == "p" and t[j].v == ";" and depth == 0):
                if t[j].kind == "p" and t[j].v == "(":
                    depth += 1
                elif t[j].kind == "p" and t[j].v == ")":
                    depth -= 1
                elif assign is None and depth == 0 and (t[j].v == ":=" or (t[j].kind == "w" and t[j].v == "default")):
                    assign = j
                j += 1
            if assign is not None and j < len(t):
                m = _CONST_VALUE.match(text[t[assign].end:t[j].start])
                if m:
                    lit = m.group("str") or m.group("num") or m.group("dt")
                    out.setdefault(t[i].v, lit.lstrip("nN") if m.group("str") else lit)
            i = j
        i += 1
    return out


def with_constants(text: str, own: dict[str, str], qualified: dict[str, str]) -> str:
    """The text with each use of a package constant replaced by its literal (`constants`): an unqualified name of the
    function's own package (own: name -> literal), or PACKAGE.NAME / OWNER.PACKAGE.NAME of any package read
    (qualified: 'package.name' -> literal). Comments and literals are left as they are; a name followed by CONSTANT
    (the declaration itself) is not replaced. Used only to read the literals a text compares, searches or wraps
    with, never to run anything."""
    if not own and not qualified:
        return text or ""
    out, last = [], 0
    for s in call_sites_spans(text):
        parts, start, end, nxt = s
        lit = None
        if nxt != "constant":
            if len(parts) >= 2:
                lit = qualified.get("%s.%s" % parts[-2:])
            elif len(parts) == 1:
                lit = own.get(parts[0])
        if lit is not None:
            out.append(text[last:start])
            out.append(lit)
            last = end
    out.append(text[last:])
    return "".join(out)


def call_sites_spans(text: str) -> list[tuple]:
    """Every name a text uses, as in `call_sites`: (parts, start, end, the word or sign after it)."""
    t = tokens(text or "")
    out: list[tuple] = []
    i = 0
    while i < len(t):
        if not _name(t[i]) or (i > 0 and t[i - 1].v == "." and t[i - 1].kind == "p"):
            i += 1
            continue
        parts, j = [t[i].v], i + 1
        while j + 1 < len(t) and t[j].v == "." and t[j].kind == "p" and _name(t[j + 1]):
            parts.append(t[j + 1].v)
            j += 2
        out.append((tuple(parts), t[i].start, t[j - 1].end, t[j].v if j < len(t) else ""))
        i = j
    return out


def package_constants(packages: dict) -> tuple[dict, dict]:
    """For the packages of a catalog (key -> Package): (package key -> its own constants, from its specification and
    the top level of its body; 'package.name' -> literal, for the constants its specification declares, which any
    unit may name, and those of its body, which its own routines may name qualified)."""
    own: dict = {}
    qualified: dict = {}
    for key, pk in packages.items():
        spec = constants(parse_spec(pk.spec).decl_text) if pk.spec else {}
        body = constants(parse_body(pk.body).init_text) if pk.body else {}
        own[key] = dict(body, **spec)
        for n, lit in own[key].items():
            qualified.setdefault("%s.%s" % (key[1], n), lit)
    return own, qualified
