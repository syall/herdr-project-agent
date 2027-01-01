"""The worker guard's checks for `pa-hook guard` (pa_hooks.hook_guard). Python standard library only (3.7+).

check_command(line, publish) refuses a Bash line only when a simple command in it (also inside $(...), `...`, <(...),
>(...), sh -c or eval, to depth 4) pushes (D1), publishes or merges a change request (D2), deletes a branch or a worktree
(D3, pa-worktree remove too), runs pa-worktree reviewed, runs the person's push tools or pa-worktree-allow (D4), pa-restart, pa-context, the
person's price fetch (D7, t-070 J2), a pa-places write (D8, t-133), pa-phone but its --link, or the Slack
listener and its outbox (pa-slack-live, pa-slack-say), or runs pa-decide; spec t-025. Of D1 and D2, the push
`git push [-u|--set-upstream] <remote> <branch>` and gh pr create, new and ready are asked of publish(kind, *args), which
answers None (it runs) or (reason, worded); with no publish they are refused as the others. When unsure, it lets the line run. check_edit(path, spaces_dir, cwd, home) refuses editor writes into .git, the Project Agent's files (evidence excepted) and the
person's git and gh settings. A fence for workers that follow their rules, not a sandbox: scripts, aliases and names
built at run time are not caught. The rules this replaced are described in docs/worker-guard-history.md.
Any line whose text names the person's tools, grant files or Slack listener is refused unless it only reads
(names_the_person). Braces, $'..' and zsh's =name are read as the shell reads them; a word the shell rewrites
(those, a glob) beside a publisher is refused (REWRITES), and so is a $'..' escape other than \\n, \\t, \\\\, \\' or \\"
(ESCAPE). A line that is not plain (PLAIN) and whose text, its quotes, braces, $ and globs taken out, names gh, a git
push or pa-decide runs only when it only reads (WRITTEN_OUT).
"""
import os
import re
import shlex

SHOWN = 300  # longest command or path quoted back in a message
TEXT_HINT = ("If this is text, not a command (a heredoc line or an unquoted argument), quote it or write it with the "
             "editor tool.")
refusal = lambda middle, hint=True: ("Refused by the Project Agent's guard: {}" + middle + (" " + TEXT_HINT if hint else "")
                                     + " There is no override.")

DENY_PUSH = refusal(" pushes to a remote. Agents never push (worker.md, Safety): commit your work and say in your report "
                    "that it is ready; the person pushes.")
DENY_PR = refusal(" publishes or merges a change request. That is the person's decision (worker.md, Safety): say in your "
                  "report that the work is ready, and the Project Agent asks them on a decision card.")
DENY_DELETE = refusal(" deletes a branch or a worktree. Deleting is the person's decision (worker.md, Safety): leave it, "
                      "and name it in your report if it should go.")
DENY_REVIEWED = refusal(". pa-worktree reviewed is the Project Agent's: a worker never records a reviewed or merged commit on the ledger. Say in your report which change request merged at which commit.", False)
DENY_TOOLS = refusal(". pa-push-main and pa-push-allow are the person's commands: a main branch is pushed only when the person answers "
                     "a push card or turns on their standing permission. Say in your report that the work is ready to release.", False)
DENY_ALLOW = refusal(". pa-worktree-allow is the person's command: they turn on their standing permission to delete clean worktrees.", False)
DENY_RESTART = refusal(". pa-restart is the person's command, or the Project Agent's at their word: a worker never "
                       "restarts a Project Agent. Say in your report what should be restarted and why.", False)
DENY_PHONE = refusal(". pa-phone is the person's screen in their own SSH login: a worker never runs it (only --link, "
                     "which prints the command and its link). Say in your report what the person should look at.", False)
DENY_SLACK = refusal(". pa-slack-live and pa-slack-say are the person's Slack listener and the Project Agent's outbox: a "
                     "worker never runs, starts, stops or signals them, nor reads their files. Say in your report what the "
                     "person should be told.", False)
DENY_CONTEXT = refusal(". pa-context is the person's command (its other subcommands are the Project Agent's own hooks): "
                       "a worker never changes a Project Agent's context settings. Say in your report what should change "
                       "and why.", False)
DENY_PRICES = refusal(". A price fetch (pa-costs prices fetch) is the person's command: it downloads a price list and writes "
                      "the profile's price file. Say in your report that the prices should be fetched.", False)
DENY_SPACE = refusal(". pa-space close and open are the person's: they choose which spaces Slack's Home tab lists. "
                     "Say in your report which space you would close or open.", False)
DENY_PLACES = refusal(". pa-places add, block, unblock, drop and start are the Project Agent's: a worker never changes the "
                      "waiting list. Say in your report what is ready or what it waits for.", False)
DENY_KNOW = refusal(". pa-know ask, answer, told, link, investigating and outdated are the Project Agent's, and pa-know delete is "
                    "the person's: a worker never writes or deletes the person's questions or answers (pa-know search, show, "
                    "recent and index stay open). Write your answer in your evidence folder and say in your report where it is.", False)
DENY_NAMED = refusal(" names the person's commands (pa-push-main, pa-push-allow, pa-worktree-allow, pa_push) or their grant "
                     "files (push-allow.json, worktree-allow.json or their backups) in a line that does more than read: only "
                     "plain readers may name them (cat, head, tail, grep, jq, wc, ls, diff, echo, cd; git log, show, diff, grep "
                     "or status with no -c and no output option; hc file read), with no redirect to a file, no $ but a "
                     "plain $NAME and no unquoted ( or ). Only the person runs these commands and writes these files. Text that names them goes in "
                     "a file written with the editor tool (git commit -F <file>; a report file's path in hc send).", False)
DENY_PUBLISH = ("Refused by the Project Agent's guard: {} publishes a change request, which runs only on the person's Publish "
                "answer for this commit (worker.md, Safety): {}. Do not publish it another way; say in your report that it is "
                "ready to publish.")
DENY_DECIDE = refusal(". pa-decide records the person's answer on a decision card: only the Project Agent runs it, never a "
                      "worker. Say in your report what should be decided.", False)
OTHER_REPO = "the command names another repository or branch (-R, --repo, -H or --head)"
ALONE = ("a publish runs only as the program of the line's one simple command, with nothing before it (no launcher, "
         "wrapper, runner, sh -c, eval, here-string, (, $, backquote, cd or other command) and in no other command's words")
DENY_SPLIT = refusal(": env -S (--split-string) reads its argument as a command line, which workers do not need: run "
                     "the command itself.", False)
EDIT = refusal(" is inside a .git folder, the Project Agent's files or the person's git and gh settings, which workers do "
               "not edit. Write reports, logs and notes in your task's evidence folder (evidence/<task-id>/ in the Project "
               "Agent's state folder). If the edit is needed, stop and report it to the Project Agent with hc send.", False)

SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")  # no ( ) inside: innermost first
ARROWS = re.compile(r"[<>&|]*")  # a redirect operator: > >> >& &> >| < << <<<
SHELLS, SHELL_C = ("sh", "bash", "zsh", "dash", "ksh", "fish"), re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")  # -c -lc -ec
GIT_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix")
KEYWORDS = ("!", "{", "if", "then", "else", "elif", "do", "while", "until")
LAUNCHERS = ("sudo", "env", "command", "builtin", "exec", "nohup", "nice", "time", "timeout", "xargs", "caffeinate", "stdbuf", "ionice", "doas", "chrt", "unbuffer",
             "noglob", "nocorrect", "-")  # the last three: zsh's precommand modifiers
ASSIGNMENT, NUMBER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*="), re.compile(r"^\d+(\.\d+)?[smhd]?$")  # 30, 2.5s, 5m
PYTHON = re.compile(r"^(python|python3|python3\.\d+|pypy.*)$")
RUNS = {"phone": ("pa-phone", "pa_phone.py"), "restart": ("pa-restart",),  # D9, D5: the programs of pa-<tool>
        "slack": ("pa-slack-live", "pa_slack_live.py", "pa-slack-say"), "decide": ("pa-decide",)}
MODULES = {"slack": ("pa_slack_live",)}  # -m <module> per tool when it is not pa_<tool>
RUNNERS = ("ssh", "rsh", "slogin", "mosh", "autossh", "sshpass", "et", "script", "tmux", "screen", "watch", "setsid")  # they run the command they are given
BRANCH_DELETE = re.compile(r"^(--delete|-[A-Za-z]*[dD][A-Za-z]*|-\S*[*?\[]\S*)$")  # -d, -D, -dr, -Df; a glob may be one
# The person's tools and grant files, named in a line's text (quote marks, backslashes and $ taken out): any line
# naming one runs only when each of its simple commands is a plain reader (plain_reader).
TOOL_NAMES = re.compile(r"(?<![\w-])(pa[-_]push[-_](allow|main)|pa[-_]worktree[-_]allow)(?!\w)|(?<!\w)pa_push(?!\w|\.py)"
                        r"|pa_push\.py\s+(allow|main)(?!\w)")  # pa_push.py allow|main runs the tool; pa_push.py alone is a file
GRANT = re.compile(r"(?<![\w-])(push|worktree)-allow(?![\w-])", re.I)  # push-allow.json, its backups, push-allow* globs
GRANT_FILE = re.compile(r"(push|worktree)-allow\.json")  # a file name, lower case
# The same names in the line's words joined with no separator, typed key names dropped: keys typed one by one.
JOINED = re.compile(r"pa[-_]push[-_](allow|main)|pa[-_]worktree[-_]allow|pa_push\.py(allow|main)|importpa_push|(push|worktree)-allow\.")
KEY_WORDS = ("space", "enter", "return", "tab")
# The Slack listener, its outbox, its terminal (pa-slack-live), as TOOL_NAMES (pa_slack_live.py alone is a file name)
SLACK_NAMES = re.compile(r"(?<![\w-])pa[-_]slack[-_](live|say)(?![\w-]|\.py)")
KILLS_SLACK = re.compile(r"(?s)(?=.*(?<![\w-])(p?kill|killall)(?![\w-]))(?=.*(slack|live|python|pypy|\brun\b))")  # its patterns
TIMEOUT_KILL = re.compile(r"(?<![\w-])(timeout(?:[ \t]+(?:-k[ \t]*\S+|--kill-after[= \t]\S+|--foreground|--preserve-status|-v|--verbose))*)[ \t]+(?:-s[ \t]*|--signal[= \t][ \t]*)(?:sig)?kill(?![\w-])")  # its signal, no command
# Readers: they take no command, write no file, evaluate no argument (not zsh's printf, test, [). git's: no -c, no output.
READERS = ("cat", "head", "tail", "grep", "egrep", "fgrep", "jq", "wc", "ls", "stat", "shasum", "sha256sum", "sha1sum", "md5",
           "md5sum", "diff", "cmp", "echo", "cd")
GIT_READS = ("grep", "log", "show", "diff", "blame", "status", "ls-files", "cat-file")
GIT_WRITES = re.compile(r"^(--o[up]|-[A-Za-z0-9]*O)")  # --output, --open-files-in-pager (or a prefix of them), -O<pager>
QUIET = ("/dev/null", "/dev/stdout", "/dev/stderr")  # redirect targets that are no file; >& 2 and >& - are descriptors
# Text the shell may run as code: a backtick, or a $ that starts no plain $NAME (${..}, $~x, $((..)), $x[..] in zsh, bash)
EXPANDS = re.compile(r"`|\$(?![A-Za-z_]\w*(?![\w\[]))")
SPLITS = re.compile(r"[\s;&|()<>]")  # a word holding one of these may be a line another program runs
PUBLISHERS = re.compile(r"(?<![\w-])(gh|git[\w-]*|pa-decide)(?![\w-])", re.I)
DEEP = refusal(" is nested more than four levels deep around gh, git or pa-decide, deeper than the guard reads.", False)
REWRITES = refusal(" holds a word the shell rewrites before it runs (a glob, {{a,b}} or {{a..b}}, $'..' with an escape, $\"..\", "
                   "=name or <n-m>) beside gh, a git push, pa-decide or the profile's publish or release tool, so the guard "
                   "cannot tell what runs. Write each word out as it runs.", False)
ESCAPE = refusal(" holds a $'..' escape other than \\n, \\t, \\\\, \\' or \\\", which the guard does not read: write the "
                 "character itself, or put the text in a file written with the editor tool.", False)
WRITTEN_OUT = refusal(" names gh, a git push, pa-decide or the profile's publish tool in a line that is not plain. Such a line "
                    "runs only with every word written out as it runs: letters, digits, . / _ - : = @ % + , ~ ^ # and '..' or "
                    "\"..\" quotes holding no $, backquote, backslash or !, with no glob or brace. Text that names them goes in "
                    "a file written with the editor tool (git commit -F, --body-file).", False)
# A plain line: its words are what runs, read as written (no $, backquote, backslash, glob, brace or group)
PLAIN = re.compile(r"""(?:[A-Za-z0-9./_\-:=@%+,~^#\s|&;<>]|'[^'$`\\!]*'|"[^"$`\\!]*")*""")
UNSAFE = re.compile(r"\\.|\$'((?:\\.|[^'\\])*\\?)'?|'[^']*'?|\"(?:\\.|[^\"\\])*\"?", re.S)  # the $'..' bodies of a line
PARAMETER = re.compile(r"\$\{(?:\([^)]*\))?[#!=~^+]*(?:\w+|[@*#?$!-])?(?:\[[^\]]*\])?(?::?[-=+?]|[#%/^,]{1,2}|:)?")
NAMES_GH = re.compile(r"(?<![\w-])gh(?![\w-])")
NAMES_GIT, NAMES_PUSH = re.compile(r"(?<![\w-])git(?!\w)"), re.compile(r"(?<!\w)(push|send-pack|http-push)(?![\w-])")
# Text the shell rewrites into other words, read in a line with its quoted text taken out (unquoted): a glob (not the
# [ and [[ commands; zsh's groups, a ( or ) inside a word), a brace list or range, zsh's =name and <n-m>; and in the
# line as written, $'..' with an escape or $"
GLOB = re.compile(r"[*?]|\[(?=\S)(?!\[\s)|\{.*(,|\.\.)")
REWRITE = re.compile(r"[*?]|\[(?=\S)(?!\[\s)|(?<=[^\s;&|()<>$=])\(|\)(?=[^\s;&|()<>])|(?<!\$)\{[^{}]*(,|\.\.)|<\d*-\d*>"
                     r"|(?:^|[\s;&|()])=[^\s=]")
GROUP = re.compile(r"(?:(?<=[^\s;&|()<>$=])|(?=\([^()]*\)[^\s;&|()<>]))\(([^()]*)\)")  # a zsh glob group in a word
GIT_PLAIN = ("add", "commit", "log", "diff", "show", "status", "grep", "ls-files", "blame", "rm", "mv", "restore",
             "checkout", "switch", "stash", "tag", "fetch", "rev-parse", "branch")  # with a rewritten word, git runs only these
OPEN, COMMA, CLOSE = "\ue000", "\ue001", "\ue002"  # unquoted { , }, held apart from quoted ones while a word is read
BRACE, UNBRACE = {"{": OPEN, ",": COMMA, "}": CLOSE}, {ord(OPEN): "{", ord(COMMA): ",", ord(CLOSE): "}"}
BRACE_MARKS = re.compile("[" + OPEN + COMMA + CLOSE + "]")
WRITE_TEXT = {t: re.compile(r"(?<![\w-])pa[-_]{0}(\.py)?(\s+-\S*)*\s+({1})(?![\w-])|pa_{0}(?![\w-]|\.py(\s|$))\S.*?(?<![\w-])({1})(?![\w-])".format(t, w)) for t, w in (("places", "add|block|unblock|drop|start"), ("know", "ask|answer|told|link|investigating|outdated|delete"))}  # normalized text, a runner's command too
PROTECTED = ("gh", "pa-decide", "git-push", "git-send-pack", "git-http-push")  # with git push, what a rewritten word may not be near


def program(word):
    """The last part of a path, in lower case: the Mac's file system finds /usr/bin/git for GIT or Git too; zsh runs
    =git as git's path."""
    return word.rstrip("/").rsplit("/", 1)[-1].lower().lstrip("=")


def unquoted(line):
    """The line with its escapes and its quoted text ('..', "..", $'..') taken out."""
    return re.sub(r"\\.|\$'(?:\\.|[^'\\])*'|'[^']*'|\"(?:\\.|[^\"\\])*\"", "", line, flags=re.S)


def respelled(line):
    """The line holds text the shell rewrites into other words than the guard reads as written (REWRITE)."""
    return bool(re.search(r"\$'[^']*\\|\$\"", line) or REWRITE.search(unquoted(line)))


def escape(line, i):
    """The character $'..' makes of the escape whose backslash is before line[i], and the index after it: \\n and \\t;
    any other is the character itself (a line holding another is refused, ESCAPE)."""
    return {"n": "\n", "t": "\t"}.get(line[i], line[i]), i + 1


def unread_escape(line):
    """The line holds a $'..' escape other than \\n, \\t, \\\\, \\' or \\" (zsh and bash read the others each their own way)."""
    return any("\\" in re.sub(r"\\[nt\\'\"]", "", m.group(1)) for m in UNSAFE.finditer(line) if m.group(1))


def plain(line):
    """Each word of the line is what runs, read as written (PLAIN, nothing respelled)."""
    return bool(PLAIN.fullmatch(line)) and not respelled(line)


def normalized(line):
    """The line's text as its words may spell it: a parameter's ${name<op> taken out (its default is what runs),
    \\n and \\t made blanks, quote marks, backslashes, braces, $, = and glob characters taken out, in lower case."""
    text = re.sub(r"\\[nt]", " ", PARAMETER.sub("", re.sub(r"\\\n", "", line)))
    return re.sub(r"[\\'\"{}$=*?\[\]()]", "", text).lower()


def names_a_publisher(text, tools=()):
    """Normalized text names gh, pa-decide, git with push in one simple command, or one of tools (programs)."""
    return bool(NAMES_GH.search(text) or re.search("pa[-_]decide", text) or any(
        NAMES_GIT.search(part) and NAMES_PUSH.search(part) for part in re.split(r"[;&|\n]", text)) or any(
        re.search(r"(?<![\w-])" + re.escape(t) + r"(?![\w-])", text) for t in tools))


def span(body):
    """The words of a brace range ({a..e}, {1..9}, {01..10..2}), or None when body is none or makes over 256."""
    m = re.fullmatch(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?|([A-Za-z])\.\.([A-Za-z])", body)
    if not m:
        return None
    digits = m.group(1) is not None
    a, b = (int(m.group(1)), int(m.group(2))) if digits else (ord(m.group(4)), ord(m.group(5)))
    by = (abs(int(m.group(3) or 1)) or 1) * (1 if b >= a else -1)
    width = max(len(m.group(1)), len(m.group(2))) if digits and re.match(r"-?0\d", m.group(1) + " " + m.group(2)) else 0
    return [str(x).zfill(width) if digits else chr(x) for x in range(a, b + (1 if by > 0 else -1), by)] if abs(b - a) // abs(by) <= 256 else None


def group(w):
    """(start, end, words) of the first {..} in w that brace expansion expands (a list or a range), or None."""
    # One pass over its braces, each { with the commas at its own depth and its }: a scan from each { to its } grows
    # with the square of a word of many {. A pair that closes later and starts earlier holds the best one so far.
    opened, best = [], None
    for m in BRACE_MARKS.finditer(w):
        k, ch = m.start(), m.group()
        if ch == OPEN:
            if opened:
                opened[-1][2] = True
            opened.append([k, [], False])  # where, its commas, holds a {
        elif ch == COMMA:
            if opened:
                opened[-1][1].append(k)
        elif opened:
            s, commas, nested = opened.pop()
            if best is None or s < best[0]:
                found = None if commas or nested else span(w[s + 1:k].translate(UNBRACE))  # a range holds no {
                best = (s, k, commas, found) if commas or found is not None else best
            if best and not opened:
                break
    if best is None:
        return None
    s, k, commas, found = best
    cuts = [s] + commas + [k]
    return s, k, [w[a + 1:b] for a, b in zip(cuts, cuts[1:])] if commas else found


def live(word):
    """word with each { that brace expansion never expands made a plain { (and its } a plain }): one with no }, and one
    with no comma, no group it expands inside and no range. Expanding a group keeps these as they are, so the words
    made of word need no scan past them."""
    chars, opened = list(word), []  # opened: [where, has a comma, holds a {, holds one that expands]
    for m in BRACE_MARKS.finditer(word):
        k, ch = m.start(), m.group()
        if ch == OPEN:
            if opened:
                opened[-1][2] = True
            opened.append([k, False, False, False])
        elif ch == COMMA:
            if opened:
                opened[-1][1] = True
        elif opened:
            s, comma, holds, holds_live = opened.pop()
            if comma or holds_live or not holds and span(word[s + 1:k].translate(UNBRACE)) is not None:
                if opened:
                    opened[-1][3] = True
            else:
                chars[s], chars[k] = "{", "}"
    for s, _, _, _ in opened:
        chars[s] = "{"
    return "".join(chars)


def braces(word):
    """The words brace expansion makes of word, its unquoted { , } held as OPEN, COMMA, CLOSE: outermost first, empty
    words dropped (bash). Past 256 words, or 2**20 characters read in them, it stays as written, which GLOB finds."""
    if OPEN not in word:
        return [word.translate(UNBRACE) if COMMA in word or CLOSE in word else word]
    todo, done, read = [live(word)], [], 0
    while todo and len(done) + len(todo) <= 256 and read <= 1 << 20:
        w = todo.pop(0)
        read += len(w)
        found = group(w)
        if found is None:
            done.append(w)
        else:
            todo[:0] = [x for x in (w[:found[0]] + a + w[found[1] + 1:] for a in found[2]) if x]
    return [word.translate(UNBRACE)] if todo else [w.translate(UNBRACE) for w in done]


def shown(text):
    return text if len(text) <= SHOWN else text[:SHOWN - 3] + "..."


def simple_commands(line, redirects=None):
    """The simple commands of a line, as lists of words: quote marks, escapes, comments and redirect targets taken out,
    $'..' decoded, $".." read as "..", brace lists and ranges expanded (braces). Each redirect is added to redirects as
    [operator, target] (target None when no word follows it), a comment as ["#", its text]."""
    commands, words, word, drop, i, n = [], [], None, False, 0, len(line)  # drop: the next word is a redirect target
    redirects = [] if redirects is None else redirects
    while i < n:
        c = line[i]
        if c == "#" and word is None:  # a comment, up to the line break whatever quote marks it holds; zsh -i runs it as
            end = n if line.find("\n", i) < 0 else line.find("\n", i)  # words, so it is kept as a target, read as a line
            redirects.append(["#", line[i + 1:end]])
            i, drop = end, False
        elif c in "'\"" or c == "$" and line.startswith(("$'", '$"'), i):  # up to the closing quote, or the end of the text
            ansi, quote = line.startswith("$'", i), line[i + 1] if c == "$" else c
            i, word = i + (2 if c == "$" else 1), word if word is not None else []
            while i < n and line[i] != quote:
                if line[i] == "\\" and i + 1 < n and (ansi or quote == '"' and line[i + 1] in '$`"\\\n'):  # in "..": only these
                    char, i = escape(line, i + 1) if ansi else (line[i + 1], i + 2)
                else:
                    char, i = line[i], i + 1
                word.append(char)
            i += 1
        elif c == "$" and line.startswith("${", i):  # a parameter: its braces and commas are no brace expansion
            end = n if line.find("}", i) < 0 else line.find("}", i) + 1
            word = (word if word is not None else []) + list(line[i:end])
            i = end
        elif c not in " \t;&|()\n\r<>":  # a character of the word; a backslash escapes the next one
            char, i = (line[i + 1:i + 2], i + 2) if c == "\\" else (BRACE.get(c, c), i + 1)
            if char not in ("", "\n"):  # a backslash before a line break joins the lines
                word = word if word is not None else []
                word.append(char)
        else:
            redirect = c in "<>" or line.startswith("&>", i)
            if c in "<>" and word and "".join(word).isdigit() and line[i - 1].isdigit():
                word = None  # 2>: the file descriptor
            if word is not None and not drop:
                words += braces("".join(word))
            elif word is not None:
                redirects[-1][1] = "".join(word).translate(UNBRACE)
            drop, word = drop and word is None, None
            if redirect:  # > >> >& &> < << <<< and the next word, its target
                start, i, drop = i, ARROWS.match(line, i).end(), True
                redirects.append([line[start:i], None])
                continue
            if c not in " \t":  # the end of a simple command
                commands += [words] if words else []
                words, drop = [], False
            i += 1
    if word is not None and not drop:
        words += braces("".join(word))
    elif word is not None:
        redirects[-1][1] = "".join(word).translate(UNBRACE)
    return commands + [words] if words else commands


def skip_options(words, j, takes_value):
    """The index of the first word from j on that does not start with -, the values of takes_value skipped too."""
    while j < len(words) and words[j].startswith("-"):
        j += 2 if words[j] in takes_value else 1
    return j


def program_position(words):
    """The index of the program word: after NAME=value words, keywords and launchers with their options."""
    k, launched = 0, False
    while k < len(words) and (ASSIGNMENT.match(words[k]) or words[k] in KEYWORDS or program(words[k]) in LAUNCHERS
                              or launched and (words[k].startswith("-") or NUMBER.match(words[k]))):
        k, launched = k + 1, launched or program(words[k]) in LAUNCHERS
    return k


def fetches(words, names, first, n):  # D7: pa-costs, pa_costs.py, a module whose last dotted part is pa_costs
    py, module = first < n and PYTHON.match(names[first]), lambda k: (re.fullmatch(r"-[a-z]*?m([\w.]+)", names[k]) or (0, names[k]))[1]
    costs = next((k for k in range(first, n if py else min(first + 1, n)) if names[k] in ("pa-costs", "pa_costs.py") or "pa_costs"
                  in names[k] and module(k).rsplit(".", 1)[-1] == "pa_costs"), n)  # -m [a.b.]pa_costs, -um x, -mx, runpy, pdb
    code = next((k for k in range(first + 1, n if py else 0) if re.fullmatch(r"-[A-Za-z]*?c.*", words[k], re.S)
                 and "pa_costs" in " ".join(words[k:k + 2]).lower()), n)  # python -c '<code naming pa_costs>' [args]
    rest = re.findall(r"[\w-]+", " ".join(words[code:])) if code < costs else words[costs + 1:]
    return "prices" in rest and "fetch" in rest[rest.index("prices") + 1:]  # t-070 J2 R12: read as words, after quotes and escapes


def tool_write(words, names, first, n, after, tool, writes):
    """pa-<tool>, pa_<tool>.py or -m [a.b.]pa_<tool> with a write after it, or python -c naming pa_<tool> with a write word in or after it."""
    command, module = "pa-" + tool, "pa_" + tool
    for k in (k for k in range(first, n) if module in words[k].lower() or names[k] == command):
        if k != first and not PYTHON.match(names[first]):
            return False
        if names[k] in (command, module + ".py") or (re.fullmatch(r"-[a-z]*?m([\w.]+)", names[k]) or (0, names[k]))[1].rsplit(".", 1)[-1] == module:
            return after(k) in writes
        c = k - 1 if k - 1 > first and re.fullmatch(r"-[A-Za-z]*c", words[k - 1]) else k  # -c '<code>' or -c<code>
        if k > first and re.fullmatch(r"-[A-Za-z]*?c.*", words[c], re.S):
            return any(w in writes for w in re.findall(r"[\w-]+", " ".join(words[k:])))
    return False


def names_tool(text, tool):
    """Text naming pa-<tool> or pa_<tool> anywhere, or pa, pa.py or -m pa with the word <tool>, quote marks and
    backslashes taken out: a command a runner or a Python's -c is given, read as words and parts of words."""
    text = re.sub(r"[\\'\"]", "", text).lower()
    words = re.split(r"[^\w.-]+", text)
    return bool(re.search("pa[-_]" + tool, text)) or tool in words and any(re.fullmatch(r"(-\w*m)?pa(\.py)?", w) for w in words)


def runs(words, names, first, n, tool):
    """D9, D5: pa-<tool> as the program (pa-phone --link, which only prints, excepted), a Python's script (or pa.py
    <tool>), -m or -c, or a runner (RUNNERS, hc exec/run) given a command naming the tool, --link or not."""
    progs, mods = RUNS[tool], MODULES.get(tool, ("pa_" + tool,))
    p = first  # first may be a launcher option's value (timeout -s KILL 60 ssh, sudo -u me ssh): a runner after it counts
    while 0 < p < n and words[p - 1].startswith("-") and names[p] not in RUNNERS + ("hc",): p += program_position(["env"] + words[p + 1:])
    if p < n and (names[p] in RUNNERS or names[p] == "hc" and words[p + 1:p + 2] in (["exec"], ["run"])) and names_tool(" ".join(words[p + 1:]), tool):
        return True  # else the line is read on: env -i pa-phone ssh box ls runs pa-phone
    if not re.search(tool, " ".join(words[first:]), re.I):
        return False
    if names[first] in progs:
        return not (tool == "phone" and "--link" in words[first + 1:])
    k, py = first + 1, PYTHON.match(names[first])
    while py and k < n and words[k].startswith("-"):  # a Python's options up to its script, letter by letter
        word, k = words[k], k + 1 + (words[k] == "--check-hash-based-pycs")
        j = next((j for j, ch in enumerate(word) if ch in "cmWX"), 0) if word[1:2] != "-" else 0
        arg = (word[j + 1:] or (words[k] if k < n else "")).lower() if j else ""
        k += bool(j and not word[j + 1:])  # -c, -m, -W, -X take the rest of the word, else the next word
        if j and word[j] in "cm":  # -m pa_<tool>, -m pa <tool>, -c '<code naming the tool>'
            return (arg.rsplit(".", 1)[-1] in mods or arg == "pa" and words[k:k + 1] == [tool]) if word[j] == "m" else names_tool(arg, tool)
    return bool(py) and k < n and (names[k] in progs or names[k] == "pa.py" and words[k + 1:k + 2] == [tool])


def push_publish(words):
    """(remote, branch) when the simple command is exactly git push [-u|--set-upstream] <remote> <branch>, else None."""
    rest = words[2:] if len(words) > 2 and program(words[0]) == "git" and words[1] == "push" else []
    rest = rest[1:] if rest[:1] in (["-u"], ["--set-upstream"]) else rest
    if len(rest) == 2 and not any(w.startswith("-") for w in rest) and not re.search(r"[:+^~*@\\\s]", rest[1]):
        return tuple(rest)
    return None


def pr_publish(words, names, first):
    """(kind, *args) for gh pr create, new or ready as the program: ("create",), ("ready", <positional or None>), or
    ("other",) when it names another repository or head branch or ready has two positionals; None for anything else."""
    j = skip_options(words, first + 1, ("-R", "--repo")) if first < len(words) and names[first] == "gh" else len(words)
    k = skip_options(words, j + 1, ("-R", "--repo"))
    if words[j:j + 1] != ["pr"] or k >= len(words) or words[k] not in ("create", "new", "ready"):
        return None
    if any(re.match(r"-[A-Za-z]*[RH]|--(repo|head)(=|$)", w) for w in words[first + 1:]):
        return ("other",)
    if words[k] != "ready":
        return ("create",)
    positional = [w for w in words[k + 1:] if not w.startswith("-")]
    return ("ready", positional[0] if positional else None) if len(positional) < 2 else ("other",)


def row_of(words, d7=True, publish=None):
    """The message of the first row (D1, D2, D3, D4) that this simple command matches, or None. publish: as check_command."""
    n, names, first = len(words), [program(w) for w in words], program_position(words)
    word = lambda j: words[j] if j < n else ""
    after = lambda j: word(skip_options(words, j + 1, ()))  # the next word not starting with -
    subs, actions, i = [], [], 0  # each git word's subcommand index; each gh pr's action
    while i < n:
        if names[i] in ("git", "gh"):
            j = skip_options(words, i + 1, GIT_VALUE if names[i] == "git" else ("-R", "--repo"))
            if names[i] == "git":
                subs.append(j)
            elif word(j) == "pr":
                actions.append(word(skip_options(words, j + 1, ("-R", "--repo"))))
            i = max(i + 1, j)
        else:
            i += 1
    deleting = max([k for k, w in enumerate(words) if BRANCH_DELETE.match(w)], default=-1)  # the last delete option
    removing = max([k for k, w in enumerate(words) if w in ("-d", "--delete")], default=-1)
    pa = "pa" in " ".join(words).lower()  # every pa-<tool> row needs the letters pa
    tool = next((word(k + 1) for k in range(first, n) if names[k] == "pa.py" and (k == first or PYTHON.match(names[first]))),
                names[first][3:] if first < n and names[first][:3] == "pa-" else "")  # pa-<tool>, pa.py <tool>
    if any(word(j) in ("push", "send-pack", "http-push") or word(j) in ("subtree", "lfs") and after(j) == "push"
           for j in subs) or first < n and names[first] in ("git-push", "git-send-pack", "git-http-push"):
        row = DENY_PUSH
        target = push_publish(words) if publish else None
        if target:
            found = publish("push", *target)
            return found and (DENY_PUBLISH if found[1] else DENY_PUSH).format(shown(" ".join(shlex.quote(w) for w in words)), found[0])
    elif any(action in ("create", "new", "ready", "merge") for action in actions):
        row = DENY_PR
        target = pr_publish(words, names, first) if publish and "merge" not in actions else None
        if target:
            found = (OTHER_REPO, True) if target[0] == "other" else (ALONE, True) if first else publish(*target)
            return found and DENY_PUBLISH.format(shown(" ".join(shlex.quote(w) for w in words)), found[0])
    elif any(word(j) == "branch" and deleting > j or word(j) == "worktree" and after(j) == "remove"
             or word(j) == "update-ref" and removing > j for j in subs) or names[first:first + 1] == ["pa-worktree"] and "remove" in words[first + 1:]:
        row = DENY_DELETE
    elif names[first:first + 1] == ["pa-worktree"] and "reviewed" in words[first + 1:]: row = DENY_REVIEWED  # it writes the ledger
    elif first < n and (names[first] in ("pa-push-main", "pa-push-allow", "pa_push.py", "pa-worktree-allow")
                        or PYTHON.match(names[first]) and "pa_push.py" in names[first + 1:]):  # t-168: pa-worktree-allow too
        row = DENY_ALLOW if names[first] == "pa-worktree-allow" else DENY_TOOLS
    elif pa and (tool == "decide" or runs(words, names, first, n, "decide")):
        row = DENY_DECIDE
    elif pa and (tool in ("restart", "context") or any(runs(words, names, first, n, t) for t in RUNS)):  # pa-restart, pa-context
        row = DENY_CONTEXT if tool == "context" else DENY_RESTART if tool == "restart" or runs(
            words, names, first, n, "restart") else DENY_SLACK if runs(words, names, first, n, "slack") else DENY_PHONE
    elif pa and tool_write(words, names, first, n, after, "places", ("add", "block", "unblock", "drop", "start")):
        row = DENY_PLACES
    elif pa and tool_write(words, names, first, n, after, "know", ("ask", "answer", "told", "link", "investigating", "outdated", "delete")):
        row = DENY_KNOW
    elif pa and tool == "space" and any(w.lower() in ("close", "open") for w in words[first + 1:]):
        row = DENY_SPACE
    elif d7 and fetches(words, names, first, n):  # d7: the line names pa-costs or pa_costs (check_command's prefilter)
        row = DENY_PRICES
    else:
        return None
    return row.format(shown(" ".join(shlex.quote(w) for w in words)))


def near_a_publisher(words, names):
    """The simple command names gh, pa-decide, a git push (or git with a subcommand not in GIT_PLAIN) or one of names."""
    progs = [program(w) for w in words]
    git = next((k for k, p in enumerate(progs) if p == "git"), None)
    sub = words[skip_options(words, git + 1, GIT_VALUE):][:1] if git is not None else []
    return any(p in PROTECTED + tuple(names) for p in progs) or git is not None and (
        any(w in ("push", "send-pack", "http-push") for w in words) or sub[:1] != [] and sub[0] not in GIT_PLAIN)


def rewritten_program(words, names):
    """The program word is one the shell rewrites (GLOB) into a name the guard reads (a publisher, launcher or runner:
    the glob read as a pattern, [!..] as more than it matches), or a brace list past 256 words."""
    k = program_position(words)
    word = words[k] if k < len(words) else ""
    if word in ("[", "[[") or not GLOB.search(word):
        return False
    pattern = "".join(".*" if c == "*" else "." if c == "?" else c if c in "[]" else re.escape(c) for c in program(word))
    try:
        return any(re.fullmatch(pattern, p) for p in PROTECTED + tuple(names) + LAUNCHERS + SHELLS + RUNNERS + ("git", "eval")) \
            or bool(re.search(r"\{.*(,|\.\.)", word))
    except re.error:  # an unclosed [: a letter in bash, an error in zsh
        return False


def judge(line, depth, d7, publish=None, quoted=False, names=()):
    """The verdict on a line met at this depth of nesting (wrappers, substitutions, words); deeper than 4 is refused
    when it names gh, git or pa-decide. Below the line itself a publish is refused (ALONE). quoted: the line is a word
    or redirect target of another command (ssh's, tmux's, a here-string's), whose commands count only when they are
    gh, pa-decide or a git push. names: the profile's publish and release tools, for REWRITES."""
    if depth > 4:
        return DEEP.format(shown(line)) if PUBLISHERS.search(line) else None
    if unread_escape(line):
        return ESCAPE.format(shown(line))
    found, redirects, inner = None, [], publish and (lambda *_: (ALONE, True))
    again = lambda text, inside=quoted: judge(text, depth + 1, d7, inner, inside, names)
    rewrites = respelled(line)
    for _ in range(8):  # substitutions, innermost first: each body is a line of its own
        bodies = []
        line = SUBSTITUTION.sub(lambda m: bodies.append(next(g for g in m.groups() if g is not None)) or " ", line)
        found = next((f for f in (again(body) for body in bodies) if f), None)
        if found or not bodies:
            break
    grouped = GROUP.sub(lambda m: "{" + m.group(1).replace("|", ",") + ",}", line) if rewrites and not found else line
    if grouped != line:  # zsh's glob groups, read as brace lists of their alternatives (and none): more than they match
        found = next((REWRITES.format(shown(line)) for words in simple_commands(grouped) if not plain_reader(words)
                      and near_a_publisher(words, names)), None)
    for words in [] if found else simple_commands(line, redirects):
        first, shell, env = program_position(words) if quoted else 0, False, False
        named = program(words[first]) if quoted and first < len(words) else ""
        reads = not quoted or named in ("gh", "pa-decide") or named.startswith("git") and "push" in " ".join(words[first:])
        found = row_of(words, d7, publish) if reads else None
        if not found and rewrites and (rewritten_program(words, names) or not plain_reader(words) and near_a_publisher(words, names)):
            found = REWRITES.format(shown(" ".join(shlex.quote(w) for w in words)))
        for k, w in enumerate([] if found else words):
            name = program(w)
            if name == "eval":  # the words after it are a line of their own
                found = again(" ".join(words[k + 1:]))
                break
            env = env and not ASSIGNMENT.match(w)  # env's options end at its first NAME=value
            if env and re.match(r"--s|-[^-]*S", w):  # -S, -iS<line>, --split-string[=], --s
                text = " ".join(shlex.quote(w) for w in words)
                found = names_the_person(text) or DENY_SPLIT.format(shown(text))
                break
            if shell and SHELL_C.match(w) and k + 1 < len(words):  # sh -c '<line>'
                found, shell = again(words[k + 1]), False
                if found:
                    break
            shell, env = shell or name in SHELLS, env or name == "env" and (k < first or not quoted)
        texts = [] if found or words[:2] == ["hc", "send"] else [w for w in words if SPLITS.search(w)]
        for text in texts if texts and not plain_reader(words) else []:  # hc send's text is a message, not a command
            found = again(text, True)
            if found:
                break
        if found:
            break
    for target in [] if found else [t for _, t in redirects if t and SPLITS.search(t)]:  # a here-string's line, a comment
        found = again(target, True)
        if found:
            break
    return found


def plain_reader(words):
    """A simple command that only reads: a reader (READERS, git's GIT_READS with no -c and no output or pager option, hc
    file read) as its first word, with no NAME=value before it and no word that expands to code."""
    if not words or any(EXPANDS.search(w) for w in words):
        return False
    if words[0] in READERS or words[:3] == ["hc", "file", "read"]:
        return True
    j = 1
    while words[0] == "git" and j < len(words) and words[j] in ("-C", "--no-pager"):
        j += 2 if words[j] == "-C" else 1
    return words[0] == "git" and j < len(words) and words[j] in GIT_READS and not any(GIT_WRITES.match(w) for w in words)


def names_the_person(line):
    """The refusal for a line that names the person's tools or grant files (TOOL_NAMES, GRANT, JOINED) anywhere in its
    text (quotes, substitutions, heredocs too), unless no ( or ) is unquoted (a glob group, subshell or zsh qualifier:
    /tmp(echo '..' c) runs code), each simple command is a plain reader and no redirect writes or expands; else None."""
    text = re.sub(r"[\\'\"$]", "", re.sub(r"\\\n", "", line)).lower()  # a backslash-newline joins the words it splits
    joined = "".join(w for w in text.split() if w not in KEY_WORDS)
    slack = SLACK_NAMES.search(text) or KILLS_SLACK.match(TIMEOUT_KILL.sub(r"\1", text))
    if not (slack or TOOL_NAMES.search(text) or GRANT.search(text) or JOINED.search(joined)):
        return None
    return None if reads_only(line) else (DENY_SLACK if slack else DENY_NAMED).format(shown(line))


def reads_only(line):
    """No ( or ) is unquoted (a glob group, subshell or zsh qualifier runs code), each simple command is a plain reader
    and no redirect writes or expands."""
    redirects = []
    readers = not re.search(r"[()]", unquoted(line)) and all(plain_reader(words) for words in simple_commands(line, redirects))
    return readers and not any(EXPANDS.search(t or "") or ">" in op and not (t in QUIET or op == ">&" and re.fullmatch(r"\d+|-", t or ""))
                               for op, t in redirects)


def check_command(line, publish=None, names=()):
    """None when the Bash line may run; else the refusal of the first row its simple commands match (spec 3), or the
    refusal of a line naming the person's tools or grant files outside plain readers. publish(kind, *args) answers for
    the publish forms of D1 and D2 (module docstring): None, or (reason, worded); a push not worded keeps D1's message.
    names: the programs of the profile's publish and release tools, refused beside a word the shell rewrites."""
    if not isinstance(line, str):
        return None
    d7 = re.search("pa[_-]costs", re.sub(r"[\\'\"$\n]", "", line).lower())
    found = judge(line, 0, d7, publish, False, names) or names_the_person(line)
    text = None if found else normalized(line)
    decide, wrote = text is not None and re.search("pa[-_]decide", text), text is not None and next((t for t, r in WRITE_TEXT.items() if r.search(text)), None)
    if found or not (decide or wrote or not plain(line) and names_a_publisher(text)) or reads_only(line):
        return found
    return (DENY_DECIDE if decide else {"know": DENY_KNOW, "places": DENY_PLACES}.get(wrote, WRITTEN_OUT)).format(shown(line))


# ---- The editor rule (t-007 R8, kept by t-025) --------------------------------------------------------------------

def starts_of(cwd):
    """The folders the line may start in, as a tuple: the hook passes several (it does not assume its folder)."""
    if cwd is None:
        return (os.getcwd(),)
    folders = [cwd] if isinstance(cwd, str) else [c for c in cwd if c]
    return tuple(dict.fromkeys(os.path.normpath(os.path.abspath(c)) for c in folders)) or (os.getcwd(),)


STATE_FILES = ("ledger.json", "journal.jsonl", "rules.json", "space.json", "agent.json", "content/", "queue.json",
               "waiting.json", "start-order.json", "task-order.json", "ledger-archive.json")  # content/, queue.json: t-052, tool-written only; waiting.json (pa-places), start-order.json (the panel): t-083; task-order.json (the panel): t-097; space.json (the panel, the PA at the person's word): t-211
# The worktree's task record and its hook settings, wherever they are.
GUARDED = ((".claude", "pa-task.json"), (".claude", "settings.local.json"))


def forms(folder):
    """A folder as written and with links resolved, in lower case (the Mac's file system ignores case)."""
    if not folder:
        return set()
    return {os.path.normpath(os.path.abspath(folder)).lower(), os.path.realpath(folder).lower()}


def protected(full, tops):
    """An absolute path is inside a .git folder (or is a worktree's .git file), is a task record or hook settings file
    (GUARDED), or is inside the spaces folder other than <space>/evidence/..., or anywhere else under the home.
    Also the person's own git and gh settings (personal). tops: (forms(spaces_dir), forms(home), personal settings).
    Checked as written and after resolving links."""
    spaces, homes, personal = tops
    for low in {full.lower(), os.path.realpath(full).lower()}:
        parts = low.split(os.sep)
        if ".git" in parts:
            return True
        if tuple(parts[-2:]) in GUARDED or GRANT_FILE.match(parts[-1]):
            return True
        if any(low == top or low.startswith(top + os.sep) for top in personal):
            return True
        for top in spaces:
            if low == top or low.startswith(top + os.sep):
                rest = low[len(top) + 1:].split(os.sep)
                if len(rest) < 3 or rest[1] != "evidence":
                    return True
                break
        else:
            if any(low == top or low.startswith(top + os.sep) for top in homes):
                return True
    return False


def personal_settings():
    """The person's own git and gh settings, as folders/files (forms): ~/.gitconfig, ~/.config/git, ~/.config/gh, and
    the same under $XDG_CONFIG_HOME when it is set. Read at each check, so a test's HOME applies."""
    user = os.path.expanduser("~")
    configs = [os.path.join(user, ".config")] + [c for c in [os.environ.get("XDG_CONFIG_HOME")] if c]
    found = set(forms(os.path.join(user, ".gitconfig")))
    for config in configs:
        found |= forms(os.path.join(config, "git")) | forms(os.path.join(config, "gh"))
    return found


def check_edit(path, spaces_dir, cwd=None, home=None):
    """None when Edit/Write/MultiEdit/NotebookEdit may write path; else the refusal message.

    Refused, both for the path as written and after resolving links: anything inside a .git folder or a worktree's
    .git file; a task record or hook settings file (.claude/pa-task.json, .claude/settings.local.json); anything in
    <spaces_dir> except a space's evidence folder (<spaces_dir>/<space>/evidence/...), so decisions/, ledger.json,
    journal.jsonl, rules.json, agent.json (STATE_FILES) and the rest of the state; and, when home (the Project Agent's
    home) is given, anything else under it (profiles, core texts, tools); and the person's own git and gh settings
    (~/.gitconfig, ~/.config/git/, ~/.config/gh/, card d-048). Names are compared without case (the Mac's
    file system ignores it). cwd may be several folders; a relative path is refused when it is protected from any.
    """
    if not path:
        return None
    tops = (forms(spaces_dir), forms(home), personal_settings())
    for start in starts_of(cwd):
        given = os.path.normpath(os.path.join(start, os.path.expanduser(path)))
        if protected(given, tops):
            return EDIT.format(shown(path))
    return None
