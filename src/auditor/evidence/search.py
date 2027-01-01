"""Find the change note that explains a clue. Week 3, package B.

B1 is BM25, the standard keyword ranking. Its settings were fixed before any question was
run (week 3 plan):
- k1 = 1.5: how quickly extra repeats of a word stop adding score;
- b = 0.75: how much a long note is penalised for being long;
- words are lowercase runs of letters, digits and underscores, and a name with underscores
  also counts as its parts, so `merge_commit_sha` gives merge_commit_sha, merge, commit, sha.

Each query word counts once. A note's text is its title, its explanation and its endpoint
list, all of it as one piece.

Three more methods are compared with it, one change at a time. Their settings were also fixed
in the week 3 plan, before any of them was run:
- chunks: BM25 over the note's title plus 50-word windows with a 25-word overlap. A note's
  score is its best chunk's score;
- embeddings: a model turns each text into a list of numbers, and texts with a similar
  meaning get similar lists. Notes are ranked by cosine similarity to the question;
- hybrid: reciprocal rank fusion, which adds 1 / (60 + rank) from the two rankings.

A ranking always has a first note, even for a question about boiled eggs. `answer` tries to
add the missing "I don't know": if the best note scores below the method's cutoff, it returns
nothing. Both cutoffs failed their held-out test, so nothing uses it yet.

Search only finds and ranks evidence. It never decides a verdict.
"""

import json
import math
import re
import urllib.request
from collections import Counter
from collections.abc import Callable, Hashable

WORD = re.compile(r"[a-z0-9_]+")


def tokens(text: str) -> list[str]:
    words = []
    for word in WORD.findall(text.lower()):
        words.append(word)
        if "_" in word:
            words += [part for part in word.split("_") if part]
    return words


def note_text(note: dict) -> str:
    return " ".join([note["title"], note["body"], *note["endpoints"]])


def chunks(note: dict, size: int = 50, overlap: int = 25) -> list[str]:
    """The note's text in overlapping windows of words, each starting with its title."""
    words = " ".join([note["body"], *note["endpoints"]]).split()
    starts = range(0, max(len(words) - overlap, 1), size - overlap)
    return [" ".join([note["title"], *words[i : i + size]]) for i in starts]


class BM25:
    def __init__(self, documents: dict[Hashable, str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.counts = {key: Counter(tokens(text)) for key, text in documents.items()}
        self.lengths = {key: sum(c.values()) for key, c in self.counts.items()}
        self.average = sum(self.lengths.values()) / len(documents)
        seen_in = Counter(word for c in self.counts.values() for word in c)
        n = len(documents)
        # The usual BM25 idf, kept positive by the 1 + inside the log.
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in seen_in.items()}

    def scores(self, query: str) -> dict:
        words = set(tokens(query))
        result = {}
        for key, counts in self.counts.items():
            norm = self.k1 * (1 - self.b + self.b * self.lengths[key] / self.average)
            result[key] = sum(
                self.idf[w] * counts[w] * (self.k1 + 1) / (counts[w] + norm)
                for w in words
                if w in counts
            )
        return result


class ChunkedBM25:
    def __init__(self, notes: list[dict], size: int, overlap: int, k1: float, b: float):
        pieces = {
            (note["number"], i): text
            for note in notes
            for i, text in enumerate(chunks(note, size, overlap))
        }
        self.search = BM25(pieces, k1, b)

    def scores(self, query: str) -> dict[int, float]:
        best: dict[int, float] = {}
        for (number, _), score in self.search.scores(query).items():
            best[number] = max(best.get(number, 0.0), score)
        return best


Embed = Callable[[list[str]], list[list[float]]]

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
"""Ignores http_proxy. A proxy would get the app's code, which must not leave this computer."""


def ollama(path: str, body: dict | None = None) -> dict:
    """Call the Ollama server on this computer. Nothing is sent anywhere else."""
    request = urllib.request.Request(
        f"http://127.0.0.1:11434/api/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with DIRECT.open(request, timeout=300) as response:
        return json.load(response)


def ollama_embed(model: str) -> Embed:
    return lambda texts: ollama("embed", {"model": model, "input": texts})["embeddings"]


def cosine(a: list[float], b: list[float]) -> float:
    """1 for the same direction, 0 for unrelated. An all-zero list has no direction, so 0."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    lengths = math.hypot(*a) * math.hypot(*b)
    return dot / lengths if lengths else 0.0


class Embeddings:
    """Whole notes, with the prompts from EmbeddingGemma's model card."""

    def __init__(self, notes: list[dict], embed: Embed):
        self.embed = embed
        texts = [
            f"title: {n['title']} | text: {' '.join([n['body'], *n['endpoints']]).strip()}"
            for n in notes
        ]
        self.vectors = dict(zip([n["number"] for n in notes], embed(texts), strict=True))

    def scores(self, query: str) -> dict[int, float]:
        [vector] = self.embed([f"task: search result | query: {query}"])
        return {number: cosine(vector, v) for number, v in self.vectors.items()}


def fuse(rankings: list[dict[int, float]], k: int = 60) -> dict[int, float]:
    """Reciprocal rank fusion. Only ranks count, because the two scores have different scales."""
    return {n: sum(1 / (k + rank_of(r, n)) for r in rankings) for n in rankings[0]}


class Hybrid:
    def __init__(self, first, second, k: int = 60):
        self.first, self.second, self.k = first, second, k

    def scores(self, query: str) -> dict[int, float]:
        return fuse([self.first.scores(query), self.second.scores(query)], self.k)


def rank_of(scores: dict[int, float], right: int) -> int:
    """The right note's rank, counting ties against it: 1 + every other note scoring at least
    as high. A question that matches nothing therefore ranks last, not first by luck."""
    return 1 + sum(1 for key, s in scores.items() if key != right and s >= scores[right])


CUTOFFS = {"bm25": 11.0693, "embeddings": 0.4842}
"""The lowest best score each method may answer with. Scores of two methods are not comparable,
so each has its own. Chosen by evaluation/retrieval/abstain.py and kept so its results can be
checked. Both failed: they also silence many good plain-word questions. Do not adjust them."""


def answer(scores: dict[int, float], cutoff: float, top: int = 3) -> list[int]:
    """The best notes, best first, or an empty list when there are none or the best is too weak."""
    if not scores or max(scores.values()) < cutoff:
        return []
    return sorted(scores, key=lambda n: (-scores[n], n))[:top]
