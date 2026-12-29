"""
China Customs (GACC) Monthly Trade — freshest public source (~T+25 days)

Source: GACC English Monthly Bulletin — http://english.customs.gov.cn/statics/report/monthly.html

Two complementary tables are extracted (the bulletin intentionally publishes
them separately; the join key is the reference month):

  Tables (15)/(16) — country × HS-chapter × USD ---------------------------
  "Value of Exports/Imports by Country (Region) and by HS [Divisions]".
  Granularity: 44 partner countries × 2-digit HS chapter × USD only.
  Output: datasets/CN_GACC_TRADE_BY_COUNTRY.csv

  Tables (13)/(14) — commodity × quantity + USD (no country) -------------
  "Major Export/Import Commodities in Quantity and Value".
  Granularity: specific named commodities (e.g. "Soya beans", "Meat of bovine
  animals", "Potassium chloride") with QUANTITY and USD, no country split.
  Output: datasets/CN_GACC_TRADE_BY_COMMODITY.csv

Together these tables let you answer:
  - "Which country supplied China with oilseeds last month, in USD?"     → by_country
  - "How many tonnes of soybeans did China import last month?"            → by_commodity
These tables do not identify bilateral trade at the individual product level.

Coverage: 2024 through the current month (monthly bulletins go back further,
but URL patterns change by year). Latest month is typically T+25 days.
"""

import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests

from import_utils import ensure_datasets_dir, save_dataset

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BASE = "http://english.customs.gov.cn"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

# ── Table 15/16: HS-chapter × country ──────────────────────────────────────
TARGET_CHAPTERS: Dict[str, Tuple[List[str], str]] = {
    "02": (["chicken", "beef", "pork"], "Meat and edible meat offal"),
    "10": (["corn"],                     "Cereals"),
    "12": (["soy"],                      "Oil seeds and oleaginous fruits; miscellaneous grains, seeds"),
    "15": (["soy"],                      "Animal or vegetable fats and oils"),
    "16": (["chicken", "beef", "pork"],  "Preparations of meat, fish or crustaceans"),
    "23": (["soy"],                      "Residues and waste from the food industries; animal fodder"),
    "31": (["fertilizers"],              "Fertilisers"),
}

# ── Table 13/14: specific commodity names → commodity families ─────────────
# Exact, case-sensitive match against the bulletin's commodity label. Values
# are (commodity_family, notes). Labels outside this map are dropped.
COMMODITY_MAP: Dict[str, str] = {
    # Meat
    "Meat(including meat offal)":          "meat_total",        # used for exports (no further split published)
    "Meat of bovine animals":              "beef",
    "Meat and offal of bovine animals":    "beef",
    "Meat of swine":                       "pork",
    "Meat and offal of swine":             "pork",
    "Meat of poultry":                     "chicken",
    # Grains / oilseeds
    "Soya beans":                          "soy",
    "Soya bean oil and its fractions":     "soy",
    "Maize and maize flour":               "corn",
    # Fertilizers
    "Fertilizers":                         "fertilizers",
    "Mineral and chemical fertilizers":    "fertilizers",
    "Potassium chloride":                  "fertilizers",
    "Compound fertilizers of N,P,K":       "fertilizers",
}

# Unit normalisation — convert published qty into metric tonnes where
# possible. "-" in the source means no unit / aggregated in USD only.
UNIT_TO_TONNES: Dict[str, float] = {
    "10000T": 10_000.0,
    "T": 1.0,
    # Volumetric/count units can't be converted to tonnes — leave NaN.
    "10000L": None,
    "10000CUM": None,
    "10000CR": None,
}

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def index_url(year: int) -> str:
    this_year = datetime.now().year
    return f"{BASE}/statics/report/monthly.html" if year == this_year \
           else f"{BASE}/statics/report/monthly{year}.html"


def _http_get(url: str, attempts: int = 3) -> str:
    for i in range(attempts):
        try:
            r = requests.get(url, headers=UA, timeout=30)
            r.raise_for_status()
            r.encoding = "utf-8"
            return r.text
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(1 + i)
    return ""


def discover_tables(year: int, wanted: set) -> Dict[Tuple[int, int], str]:
    """Return {(table_no, month) -> full URL} for the given table numbers."""
    try:
        html = _http_get(index_url(year))
    except Exception as e:
        logger.warning(f"Index unreachable for {year}: {e}")
        return {}

    rows = re.findall(
        r"<tr>\s*<td>\s*（(\d+)）([^<]+)</td>\s*<td>(.*?)</td>\s*</tr>",
        html, re.DOTALL,
    )
    out: Dict[Tuple[int, int], str] = {}
    for tnum, _title, cell in rows:
        if tnum not in wanted:
            continue
        for href, mon_tok in re.findall(r'href=(\S+?)>\s*(\w+)\.?</a>', cell):
            mon_tok = mon_tok.strip(".")
            if mon_tok not in MONTH_NAMES:
                continue
            month = MONTH_NAMES.index(mon_tok) + 1
            url = href.strip('"').strip("'")
            if url.startswith("/"):
                url = BASE + url
            elif not url.startswith("http"):
                url = f"{BASE}/{url}"
            out[(int(tnum), month)] = url
    return out


# ─────────────────────────── Tables 15 / 16 ────────────────────────────────
_CHAPTER_RE = re.compile(r"^(\d{2})\b")

def parse_country_hs_table(url: str, flow: str, year: int, month: int) -> pd.DataFrame:
    html = _http_get(url)
    df = pd.read_html(StringIO(html))[0]
    raw = df.values.tolist()

    header_idx = next(
        (i for i, r in enumerate(raw) if str(r[0]).startswith("Sec") and "Div" in str(r[0])),
        None,
    )
    if header_idx is None:
        return pd.DataFrame()

    countries = [str(x).strip() for x in raw[header_idx][1:]]
    periods = [str(x).strip() for x in raw[header_idx + 1][1:]]

    recs = []
    for body_row in raw[header_idx + 2:]:
        hs_label = str(body_row[0]).strip()
        if not hs_label or hs_label.lower() == "nan":
            continue
        m = _CHAPTER_RE.match(hs_label)
        if not m:
            continue
        chapter = m.group(1).zfill(2)
        if chapter not in TARGET_CHAPTERS:
            continue
        families_list, chapter_name = TARGET_CHAPTERS[chapter]
        families = ",".join(families_list)

        for country, period_tok, cell in zip(countries, periods, body_row[1:]):
            s = str(cell).replace(",", "").replace("\xa0", " ").strip()
            if not s or s in {"-", "nan", ""}:
                continue
            try:
                val_thousand = float(s)
            except ValueError:
                continue
            ptype = "ytd" if period_tok.lower().startswith("1to") else "month"
            recs.append({
                "date": f"{year}-{month:02d}-01",
                "year": year,
                "month": month,
                "period_type": ptype,
                "flow": flow,
                "country": country,
                "hs_code": chapter,
                "hs_chapter_name": chapter_name,
                "commodity_families": families,
                "value_usd": val_thousand * 1_000.0,
            })
    return pd.DataFrame(recs)


# ─────────────────────────── Tables 13 / 14 ────────────────────────────────
def _parse_numeric(s) -> Optional[float]:
    s = str(s).replace(",", "").replace("\xa0", " ").strip()
    if not s or s in {"-", "nan"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_commodity_table(url: str, flow: str, year: int, month: int) -> pd.DataFrame:
    """Tables 13/14: variable column count.
      Jan (month=1): 6 cols — Commodity, Unit, QtyM, ValM, QtyYoY%, ValYoY%
      Feb+ (month>=2): 8 cols — ..., QtyYTD, ValYTD, QtyYoY%, ValYoY%
    Strategy: month values are always cols 2/3; YoY% are always the last two.
    """
    html = _http_get(url)
    df = pd.read_html(StringIO(html))[0]
    raw = df.values.tolist()
    if not raw:
        return pd.DataFrame()

    n_cols = len(raw[0])
    has_ytd = n_cols >= 8
    qty_ytd_idx, val_ytd_idx = (4, 5) if has_ytd else (None, None)
    yoy_qty_idx, yoy_val_idx = n_cols - 2, n_cols - 1

    recs = []
    for row in raw:
        label = str(row[0]).strip()
        if label not in COMMODITY_MAP:
            continue
        unit = str(row[1]).strip()
        qty_month = _parse_numeric(row[2])
        val_month_k = _parse_numeric(row[3])
        qty_ytd = _parse_numeric(row[qty_ytd_idx]) if qty_ytd_idx is not None else None
        val_ytd_k = _parse_numeric(row[val_ytd_idx]) if val_ytd_idx is not None else None
        qty_yoy = _parse_numeric(row[yoy_qty_idx])
        val_yoy = _parse_numeric(row[yoy_val_idx])

        mul = UNIT_TO_TONNES.get(unit)
        qty_tonnes_month = (qty_month * mul) if (qty_month is not None and mul is not None) else None
        qty_tonnes_ytd = (qty_ytd * mul) if (qty_ytd is not None and mul is not None) else None

        recs.append({
            "date": f"{year}-{month:02d}-01",
            "year": year,
            "month": month,
            "flow": flow,
            "commodity": label,
            "commodity_family": COMMODITY_MAP[label],
            "quantity": qty_month,
            "quantity_unit_raw": unit,
            "quantity_tonnes": qty_tonnes_month,
            "value_usd": (val_month_k * 1_000.0) if val_month_k is not None else None,
            "quantity_ytd": qty_ytd,
            "quantity_tonnes_ytd": qty_tonnes_ytd,
            "value_usd_ytd": (val_ytd_k * 1_000.0) if val_ytd_k is not None else None,
            "qty_yoy_pct": qty_yoy,
            "value_yoy_pct": val_yoy,
        })
    return pd.DataFrame(recs)


# ───────────────────────────────  fetch orchestration  ────────────────────
def fetch_by_country(years: List[int], max_workers: int = 6) -> pd.DataFrame:
    frames = []
    for y in years:
        urls = discover_tables(y, wanted={"15", "16"})
        if not urls:
            continue
        logger.info(f"  [by_country] {y}: {len(urls)} tables")
        def _job(item):
            (tnum, m), url = item
            flow = "Exports" if tnum == 15 else "Imports"
            try:
                return parse_country_hs_table(url, flow, y, m)
            except Exception as e:
                logger.warning(f"  parse fail {y}-{m:02d} t{tnum}: {e}")
                return pd.DataFrame()
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            for df in ex.map(_job, sorted(urls.items())):
                if not df.empty:
                    frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def fetch_by_commodity(years: List[int], max_workers: int = 6) -> pd.DataFrame:
    frames = []
    for y in years:
        urls = discover_tables(y, wanted={"13", "14"})
        if not urls:
            continue
        logger.info(f"  [by_commodity] {y}: {len(urls)} tables")
        def _job(item):
            (tnum, m), url = item
            flow = "Exports" if tnum == 13 else "Imports"
            try:
                return parse_commodity_table(url, flow, y, m)
            except Exception as e:
                logger.warning(f"  parse fail {y}-{m:02d} t{tnum}: {e}")
                return pd.DataFrame()
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            for df in ex.map(_job, sorted(urls.items())):
                if not df.empty:
                    frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def main():
    with track_run("cn_gacc_trade") as stats:
        current_year = datetime.now().year
        years = list(range(current_year - 2, current_year + 1))

        logger.info("=" * 70)
        logger.info("CHINA CUSTOMS (GACC) — Monthly trade, freshest public source")
        logger.info(f"Years: {years}")
        logger.info("=" * 70)

        out_dir = ensure_datasets_dir()
        t0 = time.time()

        # ── Tables 15/16 — country × HS-chapter × USD ──
        logger.info("Fetching tables 15/16 (country × HS chapter × USD)…")
        by_country = fetch_by_country(years)
        if not by_country.empty:
            by_country["date"] = pd.to_datetime(by_country["date"])
            by_country = by_country.sort_values(
                ["date", "flow", "hs_code", "country", "period_type"]
            ).reset_index(drop=True)
            p = out_dir / "CN_GACC_TRADE_BY_COUNTRY.csv"
            save_dataset(by_country, p, index=False)
            latest = by_country.loc[by_country.period_type == "month", "date"].max()
            logger.info(
                f"  ✓ {len(by_country):,} rows | {by_country['country'].nunique()} countries | "
                f"latest {latest.strftime('%Y-%m')} → {p.name}"
            )

            # Compatibility conversion: long format, one series for value_usd
            long = by_country.copy()
            long["date"] = pd.to_datetime(long["date"]).dt.date
            long["value"] = pd.to_numeric(long["value_usd"], errors="coerce")
            long["dims"] = long.apply(
                lambda r: {
                    "flow": str(r.get("flow") or ""),
                    "country": str(r.get("country") or ""),
                    "hs_code": str(r.get("hs_code") or ""),
                    "period_type": str(r.get("period_type") or ""),
                },
                axis=1,
            )
            long = long.dropna(subset=["value"])[["date", "value", "dims"]]
            if not long.empty:
                result = record_series(
                    long, series_id="CN_GACC_TRADE_BY_COUNTRY", run_id=stats["run_id"]
                )
                stats["rows_written"] += result.rows_written
                stats["rows_added"]   += result.rows_added
                stats["rows_revised"] += result.rows_revised
        else:
            logger.warning("  no country×HS data collected")

        # ── Tables 13/14 — commodity × quantity + USD ──
        logger.info("Fetching tables 13/14 (commodity × quantity + USD)…")
        by_commodity = fetch_by_commodity(years)
        if not by_commodity.empty:
            by_commodity["date"] = pd.to_datetime(by_commodity["date"])
            by_commodity = by_commodity.sort_values(
                ["date", "flow", "commodity_family", "commodity"]
            ).reset_index(drop=True)
            p = out_dir / "CN_GACC_TRADE_BY_COMMODITY.csv"
            save_dataset(by_commodity, p, index=False)
            latest = by_commodity["date"].max()
            n_commod = by_commodity["commodity"].nunique()
            logger.info(
                f"  ✓ {len(by_commodity):,} rows | {n_commod} commodities | "
                f"latest {latest.strftime('%Y-%m')} → {p.name}"
            )

            # Compatibility conversion: two sibling series — one for quantity (tonnes)
            # and one for USD value — sharing the same dims.
            base = by_commodity.copy()
            base["date"] = pd.to_datetime(base["date"]).dt.date
            base["dims"] = base.apply(
                lambda r: {
                    "flow": str(r.get("flow") or ""),
                    "commodity": str(r.get("commodity") or ""),
                    "commodity_family": str(r.get("commodity_family") or ""),
                },
                axis=1,
            )
            for series_id, value_col in [
                ("CN_GACC_TRADE_BY_COMMODITY_USD", "value_usd"),
                ("CN_GACC_TRADE_BY_COMMODITY_TONNES", "quantity_tonnes"),
            ]:
                long = base.copy()
                long["value"] = pd.to_numeric(long[value_col], errors="coerce")
                long = long.dropna(subset=["value"])[["date", "value", "dims"]]
                if long.empty:
                    continue
                result = record_series(long, series_id=series_id, run_id=stats["run_id"])
                stats["rows_written"] += result.rows_written
                stats["rows_added"]   += result.rows_added
                stats["rows_revised"] += result.rows_revised
        else:
            logger.warning("  no commodity×quantity data collected")

        logger.info(f"Total runtime: {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
