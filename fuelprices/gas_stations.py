import logging
import re
from io import StringIO

import pandas as pd
import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

from fuelprices.fuel_price import FuelPrice
from fuelprices.fuel_type import FuelType

logger = logging.getLogger(__name__)

price_regex = r"\d+(?:\.\d+)?"


class BlockedError(Exception):
    """The site answered with a bot-protection challenge instead of the page."""


def _fetch(url: str, station_name: str, impersonate: bool = False):
    """GET a station page, raising BlockedError on a Cloudflare challenge.

    With impersonate, the request goes through curl_cffi with a Chrome TLS and
    header fingerprint, for sites whose bot protection rejects plain requests.
    """
    if impersonate:
        response = cffi_requests.get(url, impersonate="chrome", timeout=30)
    else:
        response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    if response.headers.get("cf-mitigated") == "challenge":
        raise BlockedError(f"{station_name} blocked by Cloudflare challenge")
    response.raise_for_status()
    return response


def _normalize_whitespace(text) -> str:
    return " ".join(str(text).split())


def _parse_fuel_rows(
    df: pd.DataFrame, station_name: str, fuel_mapping: dict[str, FuelType]
) -> list[FuelPrice]:
    """Turn a DataFrame with fuel_type, price and location columns into FuelPrices.

    Rows whose fuel_type isn't in fuel_mapping, or whose price can't be parsed,
    are logged and skipped.
    """
    if df.empty:
        raise ValueError(
            f"No fuel rows found on {station_name} page; layout may have changed"
        )

    df = df[["fuel_type", "price", "location"]].fillna("")
    df = df.map(_normalize_whitespace)
    df["fuel_enum"] = df["fuel_type"].map(fuel_mapping)

    fuel_prices = []
    for row in df.itertuples(index=False):
        logger.debug(f"Processing row: {row.fuel_type}, {row.price}, {row.location}")
        if pd.isna(row.fuel_enum):
            logger.debug(f"Skipping unknown fuel type: {row.fuel_type}")
            continue
        prices = re.findall(price_regex, row.price.replace(",", "."))
        if not prices:
            logger.error(
                f"No price found for {station_name} {row.fuel_type}: {row.price!r}"
            )
            continue
        fuel_prices.append(
            FuelPrice(
                fuel_station_name=station_name,
                fuel_key=row.fuel_enum,
                price=float(prices[0]),
                location=row.location,
            )
        )

    return fuel_prices


def get_circlek_prices() -> list[FuelPrice]:
    url = "https://www.circlek.lv/degviela-miles/degvielas-cenas"

    response = _fetch(url, "CircleK")
    return parse_circlek_prices(response.text)


def parse_circlek_prices(html: str) -> list[FuelPrice]:
    tables = pd.read_html(StringIO(html), match="Degviela", skiprows=1)

    df = tables[0].iloc[:, :3]
    df.columns = ["fuel_type", "price", "location"]

    return _parse_fuel_rows(
        df,
        station_name="CircleK",
        fuel_mapping={
            "95miles": FuelType.PETROL_95,
            "98miles+": FuelType.PETROL_98,
            "Dmiles": FuelType.DIESEL,
            "miles+ XTL": FuelType.RENEWABLE_DIESEL,
            "Dmiles+": FuelType.PRO_DIESEL,
            "Autogāze": FuelType.LPG,
        },
    )


def get_virsi_prices() -> list[FuelPrice]:
    url = "https://www.virsi.lv/lv/privatpersonam/degviela/degvielas-un-elektrouzlades-cenas"

    # Virši sits behind a Cloudflare challenge that rejects plain requests.
    response = _fetch(url, "Virši", impersonate=True)
    return parse_virsi_prices(response.text)


def parse_virsi_prices(html: str) -> list[FuelPrice]:
    soup = BeautifulSoup(html, "html.parser")

    rows = []
    for card in soup.select(".fuel-block .price-card"):
        price = card.select_one(".price")
        address = card.select_one(".address")
        if price is None:
            continue
        spans = price.find_all("span")
        rows.append(
            {
                "fuel_type": card.get("data-type", "").lower(),
                "price": spans[-1].get_text() if spans else "",
                "location": address.get_text() if address else "",
            }
        )

    return _parse_fuel_rows(
        pd.DataFrame(rows, columns=["fuel_type", "price", "location"]),
        station_name="Virši",
        fuel_mapping={
            "95e": FuelType.PETROL_95,
            "98e": FuelType.PETROL_98,
            "dd": FuelType.DIESEL,
            "lpg": FuelType.LPG,
        },
    )


def get_viada_prices() -> list[FuelPrice]:
    url = "https://www.viada.lv/zemakas-degvielas-cenas/"

    response = _fetch(url, "Viada")
    return parse_viada_prices(response.text)


def parse_viada_prices(html: str) -> list[FuelPrice]:
    soup = BeautifulSoup(html, "html.parser")

    rows = []
    for row in soup.select(".fuel-table__row"):
        fuel = row.select_one(".fuel-table__fuel")
        price = row.select_one(".fuel-table__price")
        if fuel is None or price is None:
            continue
        stations = [s.get_text() for s in row.select(".fuel-table__station")]
        rows.append(
            {
                "fuel_type": fuel.get_text(),
                "price": price.get_text(" "),
                "location": ", ".join(s.strip() for s in stations),
            }
        )

    return _parse_fuel_rows(
        pd.DataFrame(rows, columns=["fuel_type", "price", "location"]),
        station_name="Viada",
        fuel_mapping={
            "95 Multi FX": FuelType.PETROL_95,
            "98 Multi FX": FuelType.PETROL_98,
            "D": FuelType.DIESEL,
            "D Multi FX": FuelType.PRO_DIESEL,
            "Gāze": FuelType.LPG,
        },
    )


def get_straujupite_prices() -> list[FuelPrice]:
    url = "https://straujupite.lv/degvielas-cenas/"

    response = _fetch(url, "Straujupīte")
    return parse_straujupite_prices(response.text)


def parse_straujupite_prices(html: str) -> list[FuelPrice]:
    soup = BeautifulSoup(html, "html.parser")

    rows = []
    for card in soup.select(".sj-fcard"):
        # The pill holds the short fuel code, e.g. "95" or "DD".
        code = card.select_one(".pill")
        price = card.select_one(".sj-fprice")
        address = card.select_one(".sj-faddr")
        if code is None or price is None:
            continue
        rows.append(
            {
                "fuel_type": code.get_text(),
                "price": price.get_text(),
                "location": address.get_text() if address else "",
            }
        )

    return _parse_fuel_rows(
        pd.DataFrame(rows, columns=["fuel_type", "price", "location"]),
        station_name="Straujupīte",
        fuel_mapping={
            "95": FuelType.PETROL_95,
            "DD": FuelType.DIESEL,
        },
    )
