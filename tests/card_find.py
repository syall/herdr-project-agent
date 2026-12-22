"""Finding the cards the tools made in a test's space, by their fields: a new card's id is c<n> (pa.new_card_id), so
a test names a tool's card by what it is, not by an id it guesses. Python standard library only."""
import json
import os
import re

ARCHIVE = "decisions-archive"


def number_of(directory, cid):
    try:
        with open(os.path.join(directory, "cards.json"), encoding="utf-8") as f:
            numbers = json.load(f).get("numbers") or {}
    except (OSError, ValueError):
        numbers = {}
    n = numbers.get(cid)
    return n if isinstance(n, int) else None


def cards(directory):
    """[(id, card)] of every card file in decisions/ and the archive (decisions/ wins), by number, then id."""
    found = {}
    for sub in (ARCHIVE, "decisions"):
        folder = os.path.join(directory, sub)
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if name.endswith(".json") and not name.startswith("."):
                try:
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        card = json.load(f)
                except (OSError, ValueError):
                    card = None
                if isinstance(card, dict):
                    found[name[:-len(".json")]] = card
    return sorted(found.items(), key=lambda x: (number_of(directory, x[0]) or 0, x[0]))


def path_of(directory, cid):
    live = os.path.join(directory, "decisions", cid + ".json")
    old = os.path.join(directory, ARCHIVE, cid + ".json")
    return old if not os.path.exists(live) and os.path.exists(old) else live


def find(directory, n=1, **fields):
    """The id of the n-th card (by number) whose fields have these values (kind=None: a card with no kind), or None."""
    hits = [cid for cid, c in cards(directory) if all(c.get(k) == v for k, v in fields.items())]
    return hits[n - 1] if len(hits) >= n else None


def worktree(directory, task, job=None, n=-1):
    """The id of a task's one-worktree Delete/Keep card (not scratch or holder): the last one made, or the n-th."""
    hits = [cid for cid, c in cards(directory) if c.get("task") == task and isinstance(c.get("worktree"), str)
            and c.get("kind") not in ("scratch", "holder") and (job is None or c.get("job") == job)]
    if not hits:
        return None
    return hits[n] if n < 0 else hits[n - 1] if len(hits) >= n else None


KINDS = (("d-queue-", "queue"), ("d-wt-batch-", "worktrees"), ("d-wt-unrecorded-", "unrecorded-worktrees"),
         ("d-wt-scratch-", "scratch"), ("d-wt-shell-", "holder"))


def old_names(directory):
    """{the name a tool gave a card before c<n> ids: card id} for the tool cards in this space, by the old rules,
    in the order the cards were made: d-queue-<n>, d-wt-batch-<n>, d-wt-unrecorded-<n>, d-wt-scratch-<n>,
    d-wt-shell-<n> and d-leftovers, d-leftovers-<n> by kind and number; d-push-<task>-<n> by task; a worktree card
    d-wt-<task>, else d-wt-<task>-<job>, then -2, -3 (the first name no card holds)."""
    out, counts = {}, {}
    taken = {cid for cid, _c in cards(directory)}
    for cid, c in cards(directory):
        kind = c.get("kind")
        prefix = next((p for p, k in KINDS if k == kind), None)
        if prefix:
            key = prefix
        elif kind == "leftovers":
            key = "d-leftovers"
        elif kind == "push":
            key = "d-push-{}-".format(c.get("task"))
        elif isinstance(c.get("worktree"), str) and c.get("task") and re.fullmatch(r"c[0-9]+", cid):
            task, job = c["task"], c.get("job")
            names = (["d-wt-{}".format(task)] if c.get("main") else []) + ["d-wt-{}-{}".format(task, job)]
            names += ["d-wt-{}-{}-{}".format(task, job, n) for n in range(2, 50)]
            name = next(n for n in names if n not in taken)
            taken.add(name)
            out[name] = cid
            continue
        else:
            continue
        counts[key] = counts.get(key, 0) + 1
        n = counts[key]
        if not re.fullmatch(r"c[0-9]+", cid):
            continue
        out[key if key == "d-leftovers" and n == 1 else "d-leftovers-{}".format(n) if key == "d-leftovers" else key + str(n)] = cid
    return out


def cid(directory, name):
    """The card a test names: `name` itself when a file has it, else the tool card old_names gives that name."""
    if os.path.exists(os.path.join(directory, "decisions", name + ".json")) or os.path.exists(
            os.path.join(directory, ARCHIVE, name + ".json")):
        return name
    return old_names(directory).get(name, name)


def label(directory, cid):
    """How the person reads card cid: c<n>."""
    n = number_of(directory, cid)
    return "c{}".format(n) if n else cid


def said(directory, text):
    """`text` with each card it names (an id, or a tool card's old name) as the person reads it: c<n>."""
    return re.sub(r"(?<![A-Za-z0-9_/.-])d-[A-Za-z0-9_-]*[A-Za-z0-9]", lambda m: label(directory, cid(directory, m.group(0))), text)


OLD = re.compile(r"d-(?:queue|push|wt|leftovers)[A-Za-z0-9_-]*")


class Names:
    """For a test case with self.dir: the cards a test names by a tool card's old name, found by their fields."""

    def cid(self, name):
        return cid(self.dir, name)

    def said(self, text):
        return said(self.dir, text)

    def argv(self, words):
        return [cid(self.dir, w) if isinstance(w, str) and OLD.fullmatch(w) else w for w in words]


NAMED = re.compile(r"(?<![A-Za-z0-9_/.-])d-[A-Za-z0-9_-]*[A-Za-z0-9]")


class Reads(Names):
    """Names, and the assertions read a card name in the expected value as the card it stands for: a whole name
    compared with a string is that card's id (a tool card's old name is the c<n> card it stands for), a name inside
    an expected text is c<n>, as the person reads it. A name no card has stays as written, so a wrong number still
    fails. A test class that checks the names themselves sets reads_names = False."""

    reads_names = True

    def _id(self, x):
        """An old name -> the card's id, "<old name>.json" -> its file name; a list of file names is sorted again,
        as a folder listing is."""
        if not self.reads_names:
            return x
        if isinstance(x, str):
            if OLD.fullmatch(x):
                return self.cid(x)
            if x.endswith(".json") and OLD.fullmatch(x[:-len(".json")]):
                return self.cid(x[:-len(".json")]) + ".json"
            return x
        if isinstance(x, (list, tuple)):
            items = [self._text(i) if isinstance(i, str) and not i.endswith(".json") else self._id(i) for i in x]
            if isinstance(x, list) and x and all(isinstance(i, str) and i.endswith(".json") for i in x) and x == sorted(x):
                items.sort()
            return type(x)(items)
        return x

    def _text(self, x):
        if not isinstance(x, str) or not self.reads_names:
            return x
        if NAMED.fullmatch(x):
            return self.cid(x)
        return NAMED.sub(lambda m: label(self.dir, cid(self.dir, m.group(0))), x)

    def _needle(self, member, container):
        if isinstance(member, str) and isinstance(container, str) and self.reads_names:
            return NAMED.sub(lambda m: label(self.dir, cid(self.dir, m.group(0))), member)
        return self._id(member)

    def assertIn(self, member, container, msg=None):
        super().assertIn(self._needle(member, container), container, msg)

    def assertNotIn(self, member, container, msg=None):
        super().assertNotIn(self._needle(member, container), container, msg)

    def assertEqual(self, first, second, msg=None):
        super().assertEqual(first, self._text(second) if isinstance(first, str) else self._id(second), msg)

    def assertNotEqual(self, first, second, msg=None):
        super().assertNotEqual(first, self._text(second) if isinstance(first, str) else self._id(second), msg)

    def assertSame(self, first, second, msg=None):
        """assertEqual with nothing read: for a file's own text, a button's value or a word echoed as typed."""
        super().assertEqual(first, second, msg)

    def md_file(self, name):
        """The evidence file of the worktree card a test names: WORKTREE-<id>.md for a c<n> card."""
        return "WORKTREE-{}.md".format(self.cid(name))

    def path(self, name):
        """The file of the card a test names (an old tool name or an id), in decisions/ or the archive."""
        return path_of(self.dir, self.cid(name))


def read(directory, cid):
    if cid is None:
        return None
    try:
        with open(path_of(directory, cid), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
