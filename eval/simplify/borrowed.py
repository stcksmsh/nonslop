"""Rewrites of modules that come with Python. Their text is read from the Python that runs this and never copied here.

A module whose fast version is written in C is cut off before it takes that version over, so that the Python code is
what is compared. An entry whose text is not in this Python's version of the module is reported and left out.
Each entry: kind ("correct" or a kind of mistake), module, what was done, text to replace, replacement.
"""
import importlib.util
from pathlib import Path

from wrong import DEPTH, ERROR, FLOAT, GLOBAL, LAZY, ORDER, RARE, SLOW, STATE

CUT_BEFORE = {"heapq": "\n# If available, use C implementation", "bisect": "\n# Overwrite above definitions"}
CORRECT = "correct"

BORROWED = [
    (CORRECT, "heapq", "a loop that stops at its condition",
     "        if newitem < parent:\n            heap[pos] = parent\n            pos = parentpos\n"
     "            continue\n        break\n",
     "        if not newitem < parent:\n            break\n        heap[pos] = parent\n        pos = parentpos\n"),
    (CORRECT, "bisect", "one call instead of two",
     "    if key is None:\n        lo = bisect_right(a, x, lo, hi)\n    else:\n"
     "        lo = bisect_right(a, key(x), lo, hi, key=key)\n",
     "    lo = bisect_right(a, x if key is None else key(x), lo, hi, key=key)\n"),
    (CORRECT, "graphlib", "asks whether the node is known",
     "        if (result := self._node2info.get(node)) is None:\n"
     "            self._node2info[node] = result = _NodeInfo(node)\n        return result\n",
     "        if node not in self._node2info:\n            self._node2info[node] = _NodeInfo(node)\n"
     "        return self._node2info[node]\n"),
    (CORRECT, "colorsys", "a table instead of six branches",
     "    if i == 0:\n        return v, t, p\n    if i == 1:\n        return q, v, p\n    if i == 2:\n"
     "        return p, v, t\n    if i == 3:\n        return p, q, v\n    if i == 4:\n        return t, p, v\n"
     "    if i == 5:\n        return v, p, q\n",
     "    return ((v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q))[i]\n"),
    (CORRECT, "shlex", "map instead of a generator", "' '.join(quote(arg) for arg in split_command)",
     "' '.join(map(quote, split_command))"),
    (CORRECT, "textwrap", "returns the list without naming it",
     "        chunks = [c for c in chunks if c]\n        return chunks\n", "        return [c for c in chunks if c]\n"),
    (RARE, "heapq", "an equal item moves up", "        if newitem < parent:", "        if newitem <= parent:"),
    (RARE, "heapq", "an equal smallest item is swapped", "if heap and heap[0] < item:", "if heap and heap[0] <= item:"),
    (ERROR, "heapq", "the text of the error for an empty heap",
     "    returnitem = heap[0]    # raises appropriate IndexError if heap is empty\n    heap[0] = item\n    _siftup(heap, 0)",
     "    if not heap:\n        raise IndexError('empty heap')\n    returnitem = heap[0]\n    heap[0] = item\n"
     "    _siftup(heap, 0)"),
    (FLOAT, "bisect", "a comparison turned around, which nan does not survive", "            if a[mid] < x:",
     "            if not a[mid] >= x:"),
    (RARE, "graphlib", "a dependency given twice counts once", "+= len(predecessors)", "+= len(set(predecessors))"),
    (STATE, "graphlib", "finished nodes are counted at the end, not when a later one fails",
     "                    self._ready_nodes.append(successor)\n            self._nfinished += 1\n",
     "                    self._ready_nodes.append(successor)\n        self._nfinished += len(nodes)\n"),
    (ERROR, "graphlib", "another word in an error text", "was already marked done", "is already marked done"),
    (ORDER, "graphlib", "nodes that get ready come in the reverse order", "self._ready_nodes.append(successor)",
     "self._ready_nodes.insert(0, successor)"),
    (LAZY, "graphlib", "nodes count as done before they are handed out",
     "            yield from node_group\n            self.done(*node_group)\n",
     "            self.done(*node_group)\n            yield from node_group\n"),
    (FLOAT, "colorsys", "the sum subtracted at once, the mistake Python itself had until 3.12",
     "(2.0-maxc-minc)", "(2.0-sumc)"),
    (RARE, "colorsys", "exactly half of the light", "    if l <= 0.5:\n        s =", "    if l < 0.5:\n        s ="),
    (RARE, "fnmatch", "a ] right after [ ends the set",
     "            if j < n and pat[j] == ']':\n                j = j+1\n", ""),
    (LAZY, "fnmatch", "filter reads its names as they are asked for",
     "    if os.path is posixpath:\n        for name in names:\n            if match(name):\n"
     "                result.append(name)\n",
     "    if os.path is posixpath:\n        return (name for name in names if match(name))\n"),
    (RARE, "shlex", "letters of other alphabets are not quoted", r"r'[^\w@%+=:,./-]', re.ASCII", r"r'[^\w@%+=:,./-]'"),
    (ERROR, "shlex", "None is refused instead of quoted", '    if not s:\n        return "\'\'"',
     '    if len(s) == 0:\n        return "\'\'"'),
    (STATE, "shlex", "tokens pushed back come out in the other order", "self.pushback.appendleft(tok)",
     "self.pushback.append(tok)"),
    (GLOBAL, "shlex", "a finished source stays open", "        self.instream.close()\n", ""),
    (RARE, "textwrap", "a word that starts with dashes breaks after them",
     "if hyphen > 0 and any(c != '-' for c in chunk[:hyphen]):", "if hyphen > 0:"),
    (RARE, "textwrap", "a width of 0 is accepted", "if self.width <= 0:", "if self.width < 0:"),
    (ERROR, "textwrap", "another word in an error text", "(must be > 0)", "(must be positive)"),
    (SLOW, "textwrap", "the length of the line is added up again for each word",
     "                    cur_len += l\n", "                    cur_len = sum(map(len, cur_line))\n"),
    (DEPTH, "graphlib", "the nodes in a cycle are looked for by calling itself",
     "        n2i = self._node2info\n        stack = []\n        itstack = []\n        seen = set()\n"
     "        node2stacki = {}\n",
     "        def reach(node, seen):\n            if node not in seen:\n                seen.add(node)\n"
     "                for successor in self._node2info[node].successors:\n                    reach(successor, seen)\n"
     "        for node in self._node2info:\n            reach(node, set())\n"
     "        n2i = self._node2info\n        stack = []\n        itstack = []\n        seen = set()\n"
     "        node2stacki = {}\n"),
]


def text(module: str) -> str:
    source = Path(importlib.util.find_spec(module).origin).read_text(encoding="utf-8")
    end = CUT_BEFORE.get(module)
    if end is None:
        return source
    kept = source[:source.index(end)]
    return kept + ("\nbisect = bisect_right\ninsort = insort_right\n" if module == "bisect" else "")
