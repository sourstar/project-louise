# gutenberg-data pilot

Chunks read: 255 of the books' 1,562 (each book read in part, its chunks spread evenly from first to last).

| lang | model | books | chunks | items | linked | statements | known property | s/chunk median | p90 | gen tok/s |
|---|---|---|---|---|---|---|---|---|---|---|
| en | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 303 | 0% | 268 | 100% | 29.5 | 44.3 | 92 |
| zh | louise-chat-qwen3.6-35b-a3b | 1 | 1 | 27 | 0% | 39 | 100% | 44.5 | 44.5 | 87 |
| it | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 343 | 0% | 320 | 100% | 42.8 | 49.2 | 94 |
| es | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 355 | 0% | 263 | 100% | 19.7 | 52.0 | 92 |
| pt | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 22 | 0% | 46 | 100% | 0.3 | 9.5 | 88 |
| el | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 116 | 0% | 199 | 96% | 10.5 | 43.6 | 71 |
| nl | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 204 | 0% | 217 | 100% | 10.2 | 16.7 | 88 |
| fi | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 114 | 0% | 129 | 100% | 12.0 | 43.8 | 92 |
| eo | louise-chat-qwen3.6-35b-a3b | 1 | 20 | 96 | 0% | 71 | 94% | 6.4 | 43.4 | 89 |
| fr | louise-chat-qwen3.8-27b | 1 | 20 | 156 | 0% | 140 | 99% | 40.8 | 144.7 | 22 |
| la | louise-chat-qwen3.8-27b | 1 | 20 | 54 | 0% | 30 | 100% | 2.1 | 36.9 | 21 |
| de | louise-chat-qwen3.8-27b | 1 | 20 | 180 | 0% | 142 | 96% | 33.5 | 74.2 | 22 |
| hu | louise-chat-qwen3.8-27b | 1 | 20 | 142 | 0% | 105 | 97% | 31.8 | 53.3 | 22 |
| ca | louise-chat-qwen3.8-27b | 1 | 14 | 108 | 0% | 96 | 100% | 22.5 | 47.6 | 22 |

## Examples

- ca gutenberg:74977: De les meves memories (—) — creator (P50) — Pompeu Gener (—)
- ca gutenberg:74977: De les meves memories (—) — publication date (P577) — 1917 (—)
- ca gutenberg:74977: La Malvasía (—) — owned by (P112) — Joan Ventura (—)
- ca gutenberg:74977: La Malvasía (—) — located in the administrative territorial entity (P17) — Barcelona (—)
- ca gutenberg:74977: Sempau (—) — notable work (P1433) — e41 (—)
- ca gutenberg:74977: Sempau (—) — occupation (P106) — author (—)
- de gutenberg:35967: Das Problem des platonischen Symposion (—) — publisher (P50) — K. u. k. Hofbuchdruckerei Carl Fromme, Wien (—)
- de gutenberg:35967: Das Problem des platonischen Symposion (—) — publication date (P275) — 1906 (—)
- de gutenberg:35967: Symposion (—) — creator (P50) — Platon (—)
- de gutenberg:35967: Gorgias (—) — creator (P50) — Platon (—)
- de gutenberg:35967: Natorp (—) — occupation (P106) — scholar (—)
- de gutenberg:35967: Symposion (—) — creator (P50) — Platon (—)
- el gutenberg:31402: Sophia Canoni (—) — producer (P170) — Iason Konstantinides (—)
- el gutenberg:31402: Iason Konstantinides (—) — book provider (P1476) — Sophia Canoni (—)
- el gutenberg:31402: Πλάτων (—) — name in native language (P1476) — Πλάτων (—)
- el gutenberg:31402: Πλάτων (—) — genre (P136) — σατυρικόν στοιχείον (—)
- el gutenberg:31402: Σωκράτης (—) — field of work (P103) — e12 (—)
- el gutenberg:31402: Σωκράτης (—) — field of work (P103) — αρετή (—)
- en gutenberg:25583: Marilynda Fraser-Cunliffe (—) — produced by (P178) — e4 (—)
- en gutenberg:25583: September 13, 1948 (—) — country (P27) — Norris, Tennessee (—)
- en gutenberg:25583: Joe McDaniel (—) — position held (P39) — e22 (—)
- en gutenberg:25583: Mr. Snyder (—) — position held (P39) — e23 (—)
- en gutenberg:25583: Philema (—) — country (P17) — Georgia (—)
- en gutenberg:25583: Philema (—) — located in the administrative territorial entity (P131) — Brown tract (—)
- eo gutenberg:20006: Dua libro de l' lingvo internacia (—) — author (P50) — Ludoviko Lazaro Zamenhof (—)
- eo gutenberg:20006: Dua libro de l' lingvo internacia (—) — publication date (P577) — 1888 (—)
- eo gutenberg:20006: lingvo internacia (—) — country (P17) — publiko (—)
- eo gutenberg:20006: unua verko (—) — price (P1545) — 25 kopekoj (—)
- eo gutenberg:20006: 10,000,000 (—) — publication date (P577) — e10 (—)
- eo gutenberg:20006: 10,000,000 (—) — mentioned in (P1545) — e11 (—)
- es gutenberg:67917: faquir rojizo (—) — located in the administrative territorial entity (P131) — Calcuta (—)
- es gutenberg:67917: faquir rojizo (—) — population (P1082) — unknown (—)
- es gutenberg:67917: Ganges (—) — located in the administrative territorial entity (P131) — Benarés (—)
- es gutenberg:67917: santuario negruzco (—) — instance of (P31) — Pagoda Nepalense (—)
- es gutenberg:67917: tigres (—) — genre (P136) — enrejado (—)
- es gutenberg:67917: tigre real (—) — located in the administrative territorial entity (P131) — árbol de copa gigantesca (—)
- fi gutenberg:19674: Tristan (—) — title (P1038) — Tristan Loonnois'lainen (—)
- fi gutenberg:19674: Tristan (—) — title (P1038) — Morholtin murhaaja (—)
- fi gutenberg:19674: Brangien (—) — position held (P39) — e8 (—)
- fi gutenberg:19674: Kuningas Mark (—) — place of birth (P19) — Tintagelin linna (—)
- fi gutenberg:19674: Tristan (—) — occupation (P106) — e8 (—)
- fi gutenberg:19674: Tristan (—) — native language (P103) — Finnish (—)
- fr gutenberg:56859: Vénus couchée (—) — creator (P170) — Velazquez (—)
- fr gutenberg:56859: Reddition de Bréda (—) — creator (P170) — Velazquez (—)
- fr gutenberg:56859: Gainsborough (—) — place of birth (P19) — Bath (—)
- fr gutenberg:56859: Gainsborough (—) — place of birth (P19) — Londres (—)
- fr gutenberg:56859: Élisa Bonaparte (—) — position held (P39) — Toscane (—)
- fr gutenberg:56859: Élisa Bonaparte (—) — country of citizenship (P19) — Toscane (—)
- hu gutenberg:76136: HERCZEG FERENC MUNKÁI (—) — publication date (P195) — 1925 (—)
- hu gutenberg:76136: HERCZEG FERENC MUNKÁI (—) — part of (P1433) — GYÜJTEMÉNYES DÍSZKIADÁS (—)
- hu gutenberg:76136: kirakat-gróf (—) — followed by (P155) — Károlyi-féle könyv (—)
- hu gutenberg:76136: Jászi Oszkár (—) — occupation (P106) — elvszabó (—)
- hu gutenberg:76136: Károlyi-könyv (—) — creator (P50) — gróf Károlyi (—)
- hu gutenberg:76136: gróf Mirabeau (—) — occupation (P106) — career maker of the French Revolution (—)
- it gutenberg:60499: PRESSO IL LIBRAIO ERNESTO OLIVA (—) — location (P625) — Contrada de' Due Muri, N. 1044 (—)
- it gutenberg:60499: Prospero Colonna (—) — date of death (P569) — Milano (—)
- it gutenberg:60499: Prospero Colonna (—) — date of death (P570) — 1523-12-28 (—)
- it gutenberg:60499: clero milanese (—) — point in time (P585) — secoli IX e X (—)
- it gutenberg:60499: governo della repubblica milanese (—) — successor (P57) — duca Filippo Maria Visconti (—)
- it gutenberg:60499: Bernardo Tasso (—) — father (P22) — Torquato (—)
- it gutenberg:60499: Bernardo Tasso (—) — mother (P26) — Torquato (—)
- la gutenberg:49697: Magistratu militari (—) — headquarters location (P112) — Magistratu militari (—)
- la gutenberg:49697: duobus Praefectis militum (—) — occupation (P106) — military prefect (—)
- la gutenberg:49697: STANCKO (—) — occupation (P106) — inspector of the dead (—)
- la gutenberg:49697: Archaeum (—) — named after (P453) — e2 (—)
- la gutenberg:49697: ARISTOTELI (—) — author (P50) — Histor. animal. (—)
- la gutenberg:49697: CASP. SCHWENCKFELD (—) — author (P50) — Theriotroph. Siles. (—)
- nl gutenberg:18221: Hugo de Vries (—) — author (P50) — Hugo de Vries (—)
- nl gutenberg:18221: Fort Rey (—) — country (P17) — Californië (—)
- nl gutenberg:18221: H. O. Wood (—) — position held (P39) — Prof. Lawson (—)
- nl gutenberg:18221: Prof. Osterhout (—) — occupation (P106) — botanicus (—)
- nl gutenberg:18221: quaternaire periode (—) — tijdstip van gebeurtenis (P585) — groot gedeelte der quaternaire periode (—)
- nl gutenberg:18221: groep van barsten in de heuvels achter Berkeley (—) — land (P131) — Californië (—)
- pt gutenberg:27310: BENTO SERRANO (—) — occupation (P106) — Astrologer (—)
- pt gutenberg:27310: BENTO SERRANO (—) — residence (P551) — SERRA DA ESTRELLA (—)
- pt gutenberg:27310: Tomarás 30 cartas (—) — number of items (P1114) — 30 (—)
- pt gutenberg:27310: Tomarás 30 cartas (—) — number of items (P1114) — cavallos pretos (—)
- pt gutenberg:27310: Principio do mundo (—) — has part (P161) — E. A letra—M. (—)
- pt gutenberg:27310: Principio do mundo (—) — has part (P161) — A noite (—)
- zh gutenberg:24232: Liao Gung Ming (—) — producer (P170) — 開宗明義章第一 (—)
- zh gutenberg:24232: 開宗明義章第一 (—) — chapter number (P710) — 1 (—)
