# Recorded 10-Ks (Candidates t08)

Real 10-K primary documents from EDGAR, recorded on 2026-10-24 through the project's own HTTP
client (`trading_agent.fetch`), so with the contact address the SEC asks for. The answers never echo
the request, so the address appears in none of them. They are public records; real company names in
them are the exception the Iter 4 `data-model.md` § Test fixtures allows for recorded responses.

All five were served as `text/html`: inline XBRL, XHTML with an `ASCII` XML declaration.

| File | Fetched from | Company, period | What it shows | Read as |
|---|---|---|---|---|
| `crmt-20260430-cut.htm` | `https://www.sec.gov/Archives/edgar/data/799850/000162828026048191/crmt-20260430.htm` | Americas Car-Mart, fiscal year to 30 April 2026 | The auditor's going-concern paragraph; Note B, tagged as the inline XBRL text block `SubstantialDoubtAboutGoingConcernTextBlock` in an `ix:continuation`; the risk factor; MD&A's "these plans have not alleviated the substantial doubt"; and a forward-looking bullet naming customers | Found |
| `riot-20251231x10k-cut.htm` | `https://www.sec.gov/Archives/edgar/data/1167419/000110465926022322/riot-20251231x10k.htm` | Riot Platforms, 2025 | A clean large company's risk factor: a fall in bitcoin "could raise substantial doubt" | Not found |
| `wtw-20251231-cut.htm` | `https://www.sec.gov/Archives/edgar/data/1140536/000119312526069307/wtw-20251231.htm` | Willis Towers Watson, 2025 | The going-concern accounting policy, as the text block `wtw:GoingConcernPolicyTextBlock`: "evaluates ... whether", then "no conditions or events ... that raise substantial doubt". Filed by another agent (DFIN): `<p>` where the others have `<div>` | Not found |
| `dtc-20251231-cut.htm` | `https://www.sec.gov/Archives/edgar/data/1870600/000187060026000013/dtc-20251231.htm` | Solo Brands, 2025 | "management believes these plans alleviate the substantial doubt", twice; "plans ... expected to alleviate such substantial doubt ... may not be successful"; and the former auditor's report on 2024, reprinted with its going-concern paragraph | Not found, alleviated |
| `psix-20251231-cut.htm` | `https://www.sec.gov/Archives/edgar/data/1137091/000162828026013207/psix-20251231.htm` | Power Solutions International, 2025 | "substantial doubt ... no longer exists"; the tax note's "removal of substantial doubt" (across a page break), "the alleviation of substantial doubt", and "Through March 31, 2025, ... substantial doubt about its ability to continue as a going concern", which on its own reads as a statement | Not found, alleviated |

## What was cut

Each real document is 2–10 MB. A fixture keeps, byte for byte:
- everything before the hidden XBRL header: the XML declaration, the filing agent's comments, the
  `<html>` element with its namespaces, the `<head>`, the opening `<body>`;
- the hidden XBRL header (`<ix:header>`), cut to its first three hidden facts and its first
  context, closed as the original is;
- the paragraphs listed above, each the whole `<div>` (or `<p>`) that holds it — with the heading
  before it where the table says so — or the whole `ix:nonNumeric` or `ix:continuation` element.

The paragraphs keep their order and are joined by `<!-- cut -->` comments; everything between them,
page headers and numbers included, is left out. The fixtures end with `</body></html>`.

## Read but not kept

The rule (`candidates/going_concern.py`) was set on these nine as well, fetched the same day the
same way, and none is kept. 14 documents in all, and six queries of the SEC's full-text search
(`efts.sec.gov/LATEST/search-index`) to find them, at no more than two requests a second.

| Company, period | Document | Read as |
|---|---|---|
| Chicago Rivet & Machine, 2025 | `.../19871/000001987126000004/cvr-20251231.htm` | Found: the auditor's doubt |
| American Shared Hospital Services, 2025 | `.../744825/000143774926010731/asha20251231_10k.htm` | Found: the auditor's doubt, after a default |
| Faraday Future, 2025 | `.../1805521/000162828026022509/ffie-20251231.htm` | Found: the auditor's doubt |
| GoPro, 2025 (10-K/A) | `.../1500435/000150043526000068/gpro-20251231.htm` | Found: the auditor's doubt, "has not been alleviated" |
| Trinseo, 2025 | `.../1519061/000110465926027518/tse-20251231x10k.htm` | Found: the auditor's doubt |
| Microvast, 2025 | `.../1760689/000162828026018264/mvst-20251231.htm` | Not found, alleviated: "will alleviate the substantial doubt" |
| Momentus, 2025 | `.../1781162/000162828026022291/mnts-20251231.htm` | Not found, alleviated: "its mitigation plans alleviate the substantial doubt" |
| Hims & Hers Health, 2025 | `.../1773751/000177375126000022/hims-20251231.htm` | Not found: "no conditions or events in the aggregate that raise substantial doubt" |
| LivaNova, 2025 | `.../1639691/000163969126000010/livn-20251231.htm` | Not found: "may raise substantial doubt about LivaNova's ability" |

`...` is `https://www.sec.gov/Archives/edgar/data`.
