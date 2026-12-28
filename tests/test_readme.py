"""The README fixes the first fresh reader reported (second run): the Python version, the clone step, where the
environment and the report go, the summary line, the URL scheme; and the written rule for dates and times.
Third run: the install lines work as written in zsh and bash (run in both shells below), and are given once.
Release 0.2.0: the package is installed from the package index; the clone of the repository is a block of its own,
for the examples.
Documentation pass: every fenced command block (```sh) is checked against the rules of an interactive zsh and bash
(no comment, no history expansion, nothing a shell would expand as a pattern or a placeholder, every variable set
before it is read, both shells parse it); the options the README names are those the command line accepts."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import socket
import subprocess
import sys

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()


FENCE = re.compile(r"^```([a-z]*)\n(.*?)^```$", re.M | re.S)


def _blocks(lang: str | None = None) -> list[str]:
    """The fenced blocks of the README, in order (only those of one language when it is given)."""
    return [m.group(2) for m in FENCE.finditer(README) if lang is None or m.group(1) == lang]


def _commands() -> list[str]:
    """The lines of the README's command blocks (```sh), stripped."""
    return [l.strip() for b in _blocks("sh") for l in b.splitlines() if l.strip()]


def test_python_version_is_any_312_or_later() -> None:
    pyproject = open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8").read()
    assert 'requires-python = ">=3.12"' in pyproject
    assert "3.12 or later" in README
    # no command needs exactly python3.12, which the first fresh reader's machine did not have
    assert not [c for c in _commands() if re.search(r"\bpython3\.12\b", c)]
    assert any(c.startswith("python3 -m venv") for c in _commands())


REPO_CLONE = 'git clone https://github.com/relationaldev/sqlverify.git "$HOME/sqlverify"'


def test_no_placeholder_clone_step() -> None:
    assert "<this repository>" not in README
    # the clone lines are the repository's own (Install) and the PostgreSQL port's (Quickstart step 1)
    assert not [c for c in _commands() if c.startswith("git clone") and "AdventureWorks-for-Postgres" not in c
                and c != REPO_CLONE]


def test_environment_and_report_have_named_places() -> None:
    cmds = _commands()
    assert "python3 -m venv ~/sqlverify-venv" in cmds
    # third run: quickstart step 5 points to Install instead of repeating its lines (see test_install_lines_given_once)
    assert "Install sqlverify** with the lines in Install above" in README
    assert "cd ~/sqlverify-aw" in cmds
    assert "~/sqlverify-aw/aw-report/report.md" in README
    assert not [c for c in cmds if re.search(r"venv \.venv", c)]


def test_summary_line_in_readme_is_what_the_cli_prints(monkeypatch: pytest.MonkeyPatch, tmp_path: os.PathLike,
                                                       capsys: pytest.CaptureFixture) -> None:
    # repair run, change 4: UNDEFINED and CANNOT TELL are counted apart from the objects that differ
    res = {"summary": {"compared": {"view": 12, "function": 3}, "differ": 2, "differ_with_cause": 1, "undefined": 1,
                       "cannot_tell": 1, "not_same": 4, "not_same_with_cause": 1},
           "left_out": [], "exit_code": 1, "objects": []}
    monkeypatch.setattr(cli, "run", lambda src, tgt, s: res)
    monkeypatch.setattr(cli.report, "write_json", lambda r, p: None)
    monkeypatch.setattr(cli.report, "markdown", lambda r: "")
    monkeypatch.chdir(tmp_path)
    code = cli.main(["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d", "--out", "out"])
    line = capsys.readouterr().out.strip()
    assert code == 1
    assert line in [l for b in _blocks("text") for l in b.splitlines()]
    for words in ('"differ" counts', "are counted apart", "UNDEFINED ON THIS DATA` and `CANNOT TELL"):
        assert words in README
    assert "not SAME" not in README


def test_url_scheme_in_the_report_is_explained() -> None:
    ep = parse("postgresql://app@127.0.0.1:5432/app?schema=app", "NO_SUCH_ENV")
    assert ep.describe().startswith("postgres://")
    assert "is written\n`postgres://app@...`" in README or "written `postgres://app@...`" in README


def test_date_and_time_rule_is_written() -> None:
    assert "### How dates and times are compared" in README
    for pair in ("Oracle `DATE`, `TIMESTAMP(n)` | PostgreSQL `timestamptz`",
                 "SQL Server `datetimeoffset` | PostgreSQL `timestamptz`",
                 "Oracle `TIMESTAMP WITH TIME ZONE` | any"):
        assert pair in README


def _first_block_after(marker: str) -> list[str]:
    """The lines of the first command block after a marker in the README, as written."""
    m = FENCE.search(README, README.index(marker))
    assert m and m.group(1) == "sh", marker
    return [l for l in m.group(2).splitlines() if l.strip()]


def _install_lines() -> list[str]:
    """The command block of the section Install, as written."""
    return _first_block_after("\n## Install\n")


def _clone_lines() -> list[str]:
    """The second command block of the section Install (the clone of the repository, for the examples)."""
    return _first_block_after("The examples (`examples/`) and the tests (`tests/`) are not part")


def test_install_lines_given_once() -> None:
    lines = _install_lines()
    assert lines == ["python3 -m venv ~/sqlverify-venv", ". ~/sqlverify-venv/bin/activate",
                     'pip install "sqlverify[postgres,oracle,mssql]"', "sqlverify --version"]
    assert _clone_lines() == [REPO_CLONE, 'export SQLVERIFY_HOME="$HOME/sqlverify"']
    cmds = _commands()
    for line in lines + _clone_lines():
        assert cmds.count(line) == 1, line
    for start in ("export SQLVERIFY_HOME", "python3 -m venv", "pip install", "sqlverify --version"):
        assert len([c for c in cmds if start in c]) == 1, start
    assert "https://pypi.org/project/sqlverify/" in README


def test_install_lines_are_written_for_zsh_and_bash() -> None:
    # zsh reads unquoted brackets as a file pattern ("no matches found"); an interactive zsh does not read "#" as a
    # comment, so a comment would be passed to pip or to sqlverify as arguments
    assert not [l for l in _install_lines() + _clone_lines() if "#" in l]
    installs = re.findall(r'pip install "[^"]*"', README)
    assert installs and all(i.startswith('pip install "sqlverify[') for i in installs), installs
    assert not [c for c in _commands() if c.startswith("pip install") and '"' not in c]


SHELLS = {"zsh": ["zsh", "-f"], "zsh interactive": ["zsh", "-f", "-i"],
          "bash": ["bash", "--noprofile", "--norc"], "bash interactive": ["bash", "--noprofile", "--norc", "-i"]}


@pytest.fixture(scope="module")
def pip_cache(tmp_path_factory: pytest.TempPathFactory) -> str:
    return str(tmp_path_factory.mktemp("pip-cache"))


@pytest.fixture(scope="module")
def local_wheel(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A folder holding a wheel of this package, built from a copy (pip leaves no build files in the repository)."""
    base = tmp_path_factory.mktemp("wheel")
    pkg, out = os.path.join(str(base), "pkg"), os.path.join(str(base), "wheels")
    shutil.copytree(os.path.join(ROOT, "src"), os.path.join(pkg, "src"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    for f in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copy(os.path.join(ROOT, f), pkg)
    p = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-q", "-w", out, pkg], capture_output=True,
                       text=True, timeout=600, env=dict(os.environ, PIP_DISABLE_PIP_VERSION_CHECK="1"))
    assert p.returncode == 0, (p.stdout + p.stderr)[-3000:]
    return out


@pytest.mark.parametrize("shell", list(SHELLS))
def test_install_lines_run_as_written(shell: str, tmp_path: os.PathLike, pip_cache: str, local_wheel: str) -> None:
    """The Install lines, unchanged, fed to the shell in a new HOME, so the environment is new. pip is also shown a
    wheel of this package (PIP_FIND_LINKS), so that the line installs this version even before it is on the package
    index (when the index holds the same version, pip may take either). Needs the package index (skipped without it)
    for the drivers; takes about a minute per shell."""
    exe = shutil.which(SHELLS[shell][0])
    if not exe:
        pytest.skip("%s is not installed" % SHELLS[shell][0])
    try:
        socket.create_connection(("pypi.org", 443), timeout=5).close()
    except OSError:
        pytest.skip("the package index cannot be reached")
    home, shim = (os.path.join(str(tmp_path), d) for d in ("home", "bin"))
    os.makedirs(home)
    os.makedirs(shim)
    # "python3" must be 3.12 or later (Install); the shim names this test's own interpreter
    os.symlink(os.path.realpath(getattr(sys, "_base_executable", sys.executable)), os.path.join(shim, "python3"))
    from sqlverify import __version__
    script = "\n".join(_install_lines()) + "\n"
    env = {"HOME": home, "PATH": shim + ":/usr/bin:/bin", "PIP_CACHE_DIR": pip_cache, "LANG": "en_US.UTF-8",
           "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_FIND_LINKS": local_wheel}
    p = subprocess.run([exe] + SHELLS[shell][1:], input=script, capture_output=True, text=True, env=env, timeout=900)
    out = p.stdout + p.stderr
    assert "sqlverify %s" % __version__ in p.stdout, out[-3000:]
    assert "ERROR" not in out and "command not found" not in out and "Invalid requirement" not in out, out[-3000:]
    assert os.path.exists(os.path.join(home, "sqlverify-venv", "bin", "sqlverify"))


def _step2_lines() -> list[str]:
    """The command block of quickstart step 2 (names, ports and passwords), as written."""
    return _first_block_after("**2. Names, ports and passwords")


def test_no_command_line_holds_an_exclamation_mark_in_double_quotes() -> None:
    # repair run, change 5: typed into an interactive zsh or bash, "...!" starts a history expansion (the third run)
    for c in _commands():
        assert not re.search(r'"[^"]*![^"]*"', c), c


@pytest.mark.parametrize("shell", list(SHELLS))
def test_step2_lines_work_when_typed(shell: str, tmp_path: os.PathLike) -> None:
    """Step 2's lines, as written, fed to each shell (interactive ones too): both passwords set, the source password
    long enough and of three kinds of character (SQL Server's rule), no error from the shell."""
    exe = shutil.which(SHELLS[shell][0])
    if not exe or not shutil.which("openssl"):
        pytest.skip("%s or openssl is not installed" % SHELLS[shell][0])
    lines = _step2_lines()
    assert any(l.startswith("export SQLVERIFY_SOURCE_PASSWORD=") for l in lines)
    script = "\n".join(lines + ['echo "S=[$SQLVERIFY_SOURCE_PASSWORD] T=[$SQLVERIFY_TARGET_PASSWORD] P=[$P]"']) + "\n"
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
    p = subprocess.run([exe] + SHELLS[shell][1:], input=script, capture_output=True, text=True, env=env, timeout=60)
    out = p.stdout + p.stderr
    for bad in ("event not found", "unmatched", "dquote>", "command not found", "bad pattern"):
        assert bad not in out, out[-2000:]
    m = re.search(r"S=\[([^\]]*)\] T=\[([^\]]*)\] P=\[([^\]]*)\]", p.stdout)
    assert m, out[-2000:]
    src, tgt, prefix = m.groups()
    assert len(src) >= 8 and len(tgt) >= 8 and prefix
    kinds = [bool(re.search(r"[A-Z]", src)), bool(re.search(r"[a-z]", src)), bool(re.search(r"[0-9]", src)),
             bool(re.search(r"[^A-Za-z0-9]", src))]
    assert sum(kinds) >= 3, src


# ---------------------------------------------------------------- documentation pass: every command block

SHELL_OWN = {"PWD", "HOME", "?"}  # variables the shell itself sets
# options of other commands that the README names: docker's, and those of the ADempiere example's script
OTHER_TOOLS_OPTIONS = {"--platform", "--accept-oracle-license"}


def _shell_faults(text: str, known: set[str]) -> list[str]:
    """What an interactive zsh or bash would do to a command block other than run it as written. Reads the block
    character by character with the shells' quoting (single quotes, double quotes, backslash, ${...}); `known` is
    the set of variables set before the block, and receives those the block sets. A fault names the rule broken:
    - "comment": a # that starts a word outside quotes (an interactive zsh passes it and the words after it on);
    - "history": a ! outside single quotes (an interactive zsh or bash expands it, also inside double quotes);
    - "pattern": * ? [ ] outside quotes (zsh stops with "no matches found");
    - "braces": { } outside quotes and outside ${...} (both shells expand {a,b});
    - "redirect": < outside quotes (a placeholder such as <name> would be read as a redirection);
    - "unset": $NAME read but set nowhere before (a placeholder a shell would expand to nothing);
    - "quote": a quote left open at the end of the block."""
    faults: list[str] = []
    state, i, n = "", 0, len(text)
    word_start = True
    while i < n:
        ch = text[i]
        if state == "'":
            if ch == "'":
                state = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            word_start = False
            continue
        if ch == "!":
            faults.append("history: %r" % text[max(0, i - 20):i + 5])
        if ch == "$":
            m = re.match(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*)|(\?)|(\())", text[i:])
            if m and m.group(4) is None:
                name = m.group(1) or m.group(2) or m.group(3)
                if name not in known and name not in SHELL_OWN:
                    faults.append("unset: $%s" % name)
                i += len(m.group(0))
                word_start = False
                continue
        if state == '"':
            if ch == '"':
                state = ""
            i += 1
            continue
        if ch in "'\"":
            state = ch
            word_start = False
            i += 1
            continue
        if ch == "#" and word_start:
            faults.append("comment: %r" % text[i:i + 40])
        elif ch in "*?[]":
            faults.append("pattern: %r" % text[max(0, i - 20):i + 5])
        elif ch in "{}":
            faults.append("braces: %r" % text[max(0, i - 20):i + 5])
        elif ch == "<":
            faults.append("redirect: %r" % text[max(0, i - 20):i + 5])
        if word_start:
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", text[i:])
            if m:
                known.add(m.group(1))
        word_start = ch in " \t\n;&|("
        i += 1
    if state:
        faults.append("quote: %s left open" % state)
    return faults


def test_the_shell_rules_catch_what_they_should() -> None:
    """The check is not empty: each rule finds its fault in a line written to break it, and passes its fixed form."""
    bad = {"export P=x   # the prefix": "comment", "# wait, then restore": "comment",
           'echo "done!"': "history", "pip install $H[x]": "pattern", "ls *.py": "pattern",
           "echo {a,b}": "braces", "cat <task_id>.json": "redirect", "echo $NEVER_SET": "unset",
           'echo "open': "quote", "sqlverify --source oracle://A@h:1/S?schema=a": "pattern"}
    for line, rule in bad.items():
        faults = _shell_faults(line, {"H"})
        assert faults and faults[0].startswith(rule), (line, faults)
    good = ['export P=x', 'pip install "${H}[x]"', "echo 'done!'", 'echo "exit code $?"', 'A=1; echo "$A"',
            'X="$(openssl rand -hex 4)"', "sqlverify --source \"oracle://A@h:1/S?schema=a\" \\\n  --out r"]
    for line in good:
        assert _shell_faults(line, {"H"}) == [], line


def test_every_code_block_is_fenced_with_its_language() -> None:
    """Every block is fenced and says what it holds (sh: commands; text: output; json, toml: a file), so that no command
    escapes the checks below; no indented code block remains."""
    langs = [m.group(1) for m in FENCE.finditer(README)]
    assert langs and set(langs) <= {"sh", "text", "json", "toml"}, langs
    assert README.count("```") == 2 * len(langs)
    outside = FENCE.sub("", README)
    assert not [l for l in outside.splitlines() if l.startswith("    ")]


def test_every_command_block_is_safe_to_type_into_zsh_and_bash() -> None:
    """Every ```sh block, in the README's order (a variable must be set by an earlier command of the README)."""
    known: set[str] = set()
    blocks = _blocks("sh")
    assert len(blocks) == 24, len(blocks)
    for b in blocks:
        assert _shell_faults(b, known) == [], b


@pytest.mark.parametrize("shell", ["zsh", "bash"])
def test_every_command_block_parses_in_both_shells(shell: str) -> None:
    """Each ```sh block read (not run: -n) by zsh and by bash: both parse it without an error."""
    exe = shutil.which(shell)
    if not exe:
        pytest.skip("%s is not installed" % shell)
    args = [exe, "-f", "-n"] if shell == "zsh" else [exe, "--noprofile", "--norc", "-n"]
    for b in _blocks("sh"):
        p = subprocess.run(args, input=b, capture_output=True, text=True, timeout=30,
                           env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"})
        assert p.returncode == 0 and not p.stderr, (b, p.stderr)


# ---------------------------------------------------------------- documentation pass: the options

def _parser_options() -> set[str]:
    return {o for a in cli.build_parser()._actions for o in a.option_strings} - {"-h", "--help"}


def _sqlverify_commands() -> list[list[str]]:
    """Every sqlverify command of the README's command blocks, as the shell would split it (continued lines joined)."""
    out = []
    for b in _blocks("sh"):
        for cmd in b.replace("\\\n", " ").splitlines():
            if cmd.startswith("sqlverify "):
                out.append(shlex.split(cmd)[1:])
    return out


def test_every_option_the_readme_names_is_accepted_and_every_option_is_named() -> None:
    accepted = _parser_options()
    in_tables = set()
    for line in README.splitlines():
        if line.startswith("| `-"):
            in_tables |= set(re.findall(r"`(--?[a-z][a-z0-9-]*)", line.split("|")[1]))
    assert in_tables == accepted, (sorted(accepted - in_tables), sorted(in_tables - accepted))
    named = set(re.findall(r"`(--[a-z][a-z0-9-]*)", README))
    assert named - accepted == OTHER_TOOLS_OPTIONS, sorted(named - accepted)
    cmds = _sqlverify_commands()
    assert len(cmds) == 13, cmds
    for words in cmds:
        assert {w for w in words if w.startswith("-")} <= accepted, words
        if words != ["--version"]:
            cli.build_parser().parse_args(words)  # exits with 2 on an option or value it does not accept


# ---------------------------------------------------------------- phase 2: the sign-off workflow

def test_the_acceptance_file_example_is_one_the_tool_reads(tmp_path: os.PathLike) -> None:
    from sqlverify import acceptance
    from sqlverify import signoff
    blocks = _blocks("toml")
    full = [b for b in blocks if "[rules]" in b]
    assert len(full) == 1 and len(blocks) == 2
    # the other block is an entry as --write-acceptance writes it (pre-filled kind and columns, empty reason and by)
    entry = [b for b in blocks if "[rules]" not in b][0]
    assert "\n".join(signoff._entry_lines("c_invoice_v", "view", ["DISCOUNT", "TOTAL"], "", "", None)).strip() in entry
    p = os.path.join(str(tmp_path), "accept.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write(full[0])
    a = acceptance.load(p)
    assert a.rules.in_force() == ["significant_digits", "trailing_blanks", "empty_string_as_null",
                                  "timestamps_to_the_second", "number_edges_set_aside"]
    assert [e.object for e in a.entries] == ["c_invoice_linetax_v", "pkg_price.label(number)", "rv_c_invoiceline"]
    for key in acceptance.ENTRY_KEYS + acceptance.RULE_KEYS:
        assert "`%s`" % key in README, key
    for kind in acceptance.NO_FIT_KINDS:
        assert "`%s`" % kind in README, kind


def test_the_summary_line_of_a_signoff_run_is_what_the_cli_prints() -> None:
    res = {"summary": {"compared": {"view": 16, "function": 8}, "differ": 10, "differ_with_cause": 1, "undefined": 3,
                       "cannot_tell": 0, "accepted": 2, "differ_not_accepted": 8, "agree_only_under_rules": 7},
           "since_last_run": {"counts": {"NEW": 2, "CHANGED": 3, "FIXED": 2}}, "left_out": [{}], "exit_code": 1,
           "signoff": {"clean": False}, "objects": [{}] * 24}
    line = cli.summary_line(res, "run2")
    assert line in [l for b in _blocks("text") for l in b.splitlines()]


def test_the_categories_and_exit_codes_in_the_readme_are_the_tools() -> None:
    from sqlverify import history
    for c in history.CATEGORIES:
        assert "| %s |" % c in README or "| NOT RUN NOW, NOT RUN BEFORE |" in README, c
    assert "| **0** |" in README and "| **1** |" in README and "| **2** |" in README
