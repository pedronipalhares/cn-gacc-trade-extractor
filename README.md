# China · GACC trade

Compare Chinese import quantities with their reported customs values. The country and commodity tables use different levels of aggregation.

**Trade and logistics** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 2 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `english.customs.gov.cn`

1. [cn_gacc_trade](extractors/cn_gacc_trade.py) → `CN_GACC_TRADE_BY_COMMODITY.csv`, `CN_GACC_TRADE_BY_COUNTRY.csv`.

**Implementation guide** — [`parse_country_hs_table()`](extractors/cn_gacc_trade.py#L155) · [`_parse_numeric()`](extractors/cn_gacc_trade.py#L209) · [`parse_commodity_table()`](extractors/cn_gacc_trade.py#L219) · [`fetch_by_country()`](extractors/cn_gacc_trade.py#L274) · [`fetch_by_commodity()`](extractors/cn_gacc_trade.py#L296)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone https://github.com/pedronipalhares/cn-gacc-trade-extractor.git
cd cn-gacc-trade-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

## Run and verify

```sh
python -m unittest -v
python run.py --check
python run.py
```

The tests load the source modules with outbound connections disabled and check local file writes, empty results, path containment and log redaction. The second command prints the [execution plan](source.json) without downloading data. The final command runs the pipeline.

## Outputs

Look under `datasets/`. The runner checks for populated files and reports how many were written during this run. A prior file can remain available when the source has no update. Check observation dates before using it.

| File or pattern | Fields and units |
| --- | --- |
| `CN_GACC_TRADE_BY_COMMODITY.csv` | `date`, `year`, `month`, `flow`, `commodity`, `commodity_family`, `quantity`, `quantity_unit_raw`, `quantity_tonnes`, `value_usd`, `quantity_ytd`, `quantity_tonnes_ytd`, `value_usd_ytd`, `qty_yoy_pct` and 1 more |
| `CN_GACC_TRADE_BY_COUNTRY.csv` | `date`, `year`, `month`, `period_type`, `flow`, `country`, `hs_code`, `hs_chapter_name`, `commodity_families`, `value_usd` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("CN_GACC_TRADE_BY_COMMODITY.csv"))
if not files:
    raise FileNotFoundError("Check the download summary and available products.")
frame = pd.read_csv(files[0], low_memory=False)
print(files[0].name, frame.shape)
print(frame.columns.tolist())
print(frame.tail(5).to_string(index=False))
```

## Troubleshooting and reproducibility

- **Access error** — Check the provider’s availability and your access rights. For HTTP 429, wait before retrying. Keep certificate verification enabled.
- **Empty or changed output** — Compare the source release with the expected fields above. Review the parser before filling gaps or treating missing values as zero.
- **Revision history** — Archive dated copies outside Git and record the retrieval date and source release. Re-running the same query can revise prior periods.

The repository tracks code and declared reference files. Credentials, local inputs, downloaded data, logs and virtual environments stay out of Git. Review the original provider’s terms before sharing derived data.
