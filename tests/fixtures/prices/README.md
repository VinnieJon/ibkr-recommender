# Recorded answers of the free price source (Tiingo)

Recorded on 2026-10-12, 17:32–17:33 Kyiv, from the development machine, through
`trading_agent.fetch.Fetcher` on the owner's free personal-use key (Iter 4 t14). The key travels in
the `Authorization` header the fetcher sets, never in a URL, and appears in none of these files.

Requests made: the list of tickers and five price windows — six in all, against the plan's 50 an
hour. Symbols spent of October 2026's 500: **three** (AAC, BBBYQ, NUKO). The list is not a
symbol.

| File | Request | What it shows |
|---|---|---|
| `supported_tickers-excerpt.csv` | `https://apimedia.tiingo.com/docs/tiingo/daily/supported_tickers.zip` | **An excerpt**: the rows of AAC, BBBYQ, NUKO, SHLD, SHLDQ and TWTR, plus the first non-dollar stock and the first mutual fund, copied unchanged from the 108,982-row list. Tests zip it again, as the source serves it |
| `AAC-2015-01-02_2015-01-09.json` | `/tiingo/daily/AAC/prices?startDate=2015-01-02&endDate=2015-01-09` | `[]`. AAC was AAC Holdings from 2014 to 2021, a SPAC from 2021 to 2023 and another company from 2026: asked by ticker, the source answers for the latest listing only. The same window in March 2022 also came back `[]` |
| `BBBYQ-2022-08-15_2022-08-22.json` | `/tiingo/daily/BBBYQ/prices?startDate=2022-08-15&endDate=2022-08-22` | A vanished company. Bed Bath & Beyond's filings then carried `BBBY`; the source lists it only under its bankruptcy ticker, `BBBYQ`, from 1992 to 2023-09-29 |
| `BBBYQ-2023-09-22_2023-10-06.json` | `/tiingo/daily/BBBYQ/prices?startDate=2023-09-22&endDate=2023-10-06` | Its last sessions: six bars, the last on 2023-09-29, though the window runs to 2023-10-06 |
| `NUKO-2024-06-05_2024-06-12.json` | `/tiingo/daily/NUKO/prices?startDate=2024-06-05&endDate=2024-06-12` | Prices as traded beside adjusted ones across the 10-for-1 split: close 1,208.88 on 2024-06-07 (adjusted 120.5447), 121.79 on 2024-06-10 with `splitFactor` 10.0, and a dividend of 0.01 on 2024-06-11 |

Each price file is the answer's body exactly as it came, untrimmed.
