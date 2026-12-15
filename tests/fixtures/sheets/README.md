# Recorded Google Sheets answers — Iter 6 t08

Recorded by `scripts/proofs/record_sheets.py` on **21 October 2026 at 18:35 Kyiv** (again after the review of PR #91, which added the tabs' sizes), as the
development service account (`trading-agent-dev`) on the development spreadsheet holding t01's
template. Every request went through the client itself — `Sheets` over `GspreadApi` — on a session
that kept each answer with the request's parameters and body, so these are exactly the client's
requests and what Google sent back; the script stops if a step sent more requests than it expects,
as a retry would.

| File | The request | Answer |
|---|---|---|
| `metadata.json` | the tabs' ids, titles and sizes (`fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))`) | 200: the template's six tabs, 101-106, each exactly as large as the agent's range |
| `header_rows.json` | every agent tab's header row and `Mine`'s first row, in one `values:batchGet` | 200: the template's headers |
| `mine_columns.json` | `Mine`'s `Symbol` and `Trail %` columns from row 2, by column, unformatted | 200: six rows the script typed — `brk.b` 12, `key` blank, `AAPL` `abc`, a blank row, `MSFT` 0.12, ` nvda ` `8,5` |
| `write_log.json` | the Log tab written whole: its line and three rows, each with a string beginning `=`, `+` or `@` | 200 |
| `row_past_the_edge.json` | Calendar's row 106, one past its last | 400: `exceeds grid limits` |
| `write_gone_tab.json` | a write naming tab id 2000000000 | 400: `No grid with id` |
| `no_spreadsheet.json` | the tabs of a spreadsheet that does not exist | 404: `Requested entity was not found.` |

What was changed after recording, and nothing else: the spreadsheet's id is `SPREADSHEET_ID` and
the account's address `SERVICE_ACCOUNT` (the recorder replaces both before writing); and on
24 October 2026, when the Congress tab was retired (Iter 6 t18, ADR 0019), its range was taken out
of `header_rows.json` — `'Congress'!A5:J5` from the request and the answer's `Congress!A5:J5`, its
header row — since the client no longer asks for it. Google answers each range of a `batchGet` on
its own, in the order asked, so the rest is the answer to the request as it is now. `metadata.json`
still lists the template's six tabs, Congress (`102`) among them, as the user's copy keeps it until
they delete it: the client finds its tabs by id and passes over the rest.

The script put `Mine` and the Log tab back as the template has them when it ended. Read back
between the writes, it also showed what the client relies on beyond t01's proofs: the three strings
stayed text (`=1+1` read back as `=1+1`, unformatted); a second write of one row left rows 2 and 3
empty; and a write of no rows cleared the whole data range — a range the request's rows do not
cover is cleared of the fields it names.

A column asked past a tab's edge is cut off quietly — `'Calendar'!A5:F5` came back as `A5:E5` —
but a row past it is refused, and with it the whole request, every tab in it. So the client reads
each tab's size first and never asks for a row a tab has not.
