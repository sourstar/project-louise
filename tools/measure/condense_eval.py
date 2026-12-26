"""How the mode's chat model rewrites a follow-up (app/ask/condense.py), case by case: the question of a PLACE, the
ordinary follow-up, and the question that already stands alone. Run on the node before and after a change of the prompt,
one short call per case at the search's own level and bound:

    python -m tools.measure.condense_eval

RIGHT is a word the rewrite must hold; for a question standing alone, that it came back as asked. The place, the
conversations and the questions are made up: nothing of a reader's is read. Exit 1 where a case is wrong.
"""
from __future__ import annotations

import re
import sys

from app.ask import condense


def _said(user: str, answer: str) -> list[dict]:
    return [{"role": "user", "content": user}, {"role": "assistant", "content": answer}]


HERE = _said("I am near Hallstatt, Gmunden District, Upper Austria, Austria. Around me, the nearest and best known first: "
             "Hallstatt (540 m, to the right); Obertraun (1.7 km, ahead); Pfarrkirche Mariä Himmelfahrt (610 m, to the right); "
             "Rudolfsturm (630 m, to the left); Schloss Grub (1.7 km, ahead); Salzwelten (1.4 km, to the left); "
             "Dachstein (9.1 km, behind); Hallstätter See (240 m, ahead).", "Understood.")
WRONG = _said("What happened here?", '"What Happened Here?" is the title of a documentary film.')
GDPR = _said("What does the GDPR say about consent?", "Consent must be freely given, specific and informed.")
NAPOLEON = _said("Chi era Napoleone?", "Napoleone Bonaparte fu imperatore dei Francesi dal 1804 al 1814.")
KEPLER = _said("Wer war Kepler?", "Johannes Kepler war ein deutscher Astronom.")

#: (what it is, the conversation, the question, the word the rewrite must hold; None: unchanged)
CASES = (
    ("a place", HERE, "What happened here?", "Hallstatt"), ("a place", HERE, "Was ist hier passiert?", "Hallstatt"),
    ("a place", HERE, "Cosa è successo qui?", "Hallstatt"), ("a place", HERE, "Que s'est-il passé ici ?", "Hallstatt"),
    ("a place", HERE, "Who lived here?", "Hallstatt"), ("a place", HERE, "What castle is that?", "Grub"),
    ("a place", WRONG + HERE, "What happened here?", "Hallstatt"),
    ("a follow-up", GDPR, "And for children?", "GDPR|consent"), ("a follow-up", NAPOLEON, "Quando è morto?", "Napoleone"),
    ("a follow-up", KEPLER, "Wo wurde er geboren?", "Kepler"), ("a follow-up", NAPOLEON + HERE, "Dove morì?", "Napoleone"),
    ("alone", NAPOLEON, "Che cos'è la fotosintesi?", None), ("alone", HERE, "Who was Napoleon?", None),
    ("alone", HERE, "When was the Treaty of Lisbon signed?", None),
)


def right(asked: str, got: str, word: str | None) -> bool:
    return got == asked if word is None else re.search(word, got) is not None


def main() -> int:
    wrong = 0
    for kind, turns, q, word in CASES:
        s = condense.standalone(turns, q)
        ok = right(q, s.text, word)
        wrong += not ok
        print(f"{'ok   ' if ok else 'WRONG'} {s.ms:6.0f} ms  {kind}: {q} -> {s.text}  [{s.by}]", flush=True)
    print(f"{len(CASES) - wrong} of {len(CASES)} right")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
