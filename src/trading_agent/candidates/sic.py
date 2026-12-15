"""An industry is the SIC's two-digit major group (candidates sad §8, "Industry"), named here.

The names, in sentence case, are:
- the SEC's own, where its list of the codes it assigns has one ending in 00 for the group —
  `1000 METAL MINING` names group 10 — from
  https://www.sec.gov/search-filings/standard-industrial-classification-sic-code-list, read
  2026-10-24, its abbreviations kept;
- otherwise the major group's title in the Standard Industrial Classification Manual, 1987, the
  classification those codes come from (OSHA's copy: https://www.osha.gov/data/sic-manual).

Every two-digit prefix the SEC's list uses is here; a code outside it is still an industry of its
own, named by its number. Funds have no SIC and count in no industry (portfolio.py).
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

MAJOR_GROUPS: Final[dict[int, str]] = {
    # Agriculture, forestry and fishing
    1: "Agricultural production-crops",
    2: "Agricultural prod-livestock & animal specialties",
    7: "Agricultural services",
    8: "Forestry",
    9: "Fishing, hunting and trapping",
    # Mining
    10: "Metal mining",
    12: "Coal mining",
    13: "Oil and gas extraction",
    14: "Mining & quarrying of nonmetallic minerals (no fuels)",
    # Construction
    15: "Building construction general contractors and operative builders",
    16: "Heavy construction other than bldg const - contractors",
    17: "Construction - special trade contractors",
    # Manufacturing
    20: "Food and kindred products",
    21: "Tobacco products",
    22: "Textile mill products",
    23: "Apparel & other finishd prods of fabrics & similar matl",
    24: "Lumber & wood products (no furniture)",
    25: "Furniture and fixtures",
    26: "Papers & allied products",
    27: "Printing, publishing, and allied industries",
    28: "Chemicals & allied products",
    29: "Petroleum refining and related industries",
    30: "Rubber and miscellaneous plastics products",
    31: "Leather & leather products",
    32: "Stone, clay, glass, and concrete products",
    33: "Primary metal industries",
    34: "Fabricated metal products, except machinery and transportation equipment",
    35: "Industrial and commercial machinery and computer equipment",
    36: "Electronic & other electrical equipment (no computer equip)",
    37: "Transportation equipment",
    38: (
        "Measuring, analyzing, and controlling instruments; photographic, medical and optical "
        "goods; watches and clocks"
    ),
    39: "Miscellaneous manufacturing industries",
    # Transportation, communications, electric, gas and sanitary services
    40: "Railroad transportation",
    41: "Local & suburban transit & interurban hwy passenger trans",
    42: "Motor freight transportation and warehousing",
    44: "Water transportation",
    45: "Transportation by air",
    46: "Pipelines, except natural gas",
    47: "Transportation services",
    48: "Communications",
    49: "Electric, gas & sanitary services",
    # Wholesale trade
    50: "Wholesale-durable goods",
    51: "Wholesale trade-non-durable goods",
    # Retail trade
    52: "Retail-building materials, hardware, garden supply",
    53: "General merchandise stores",
    54: "Retail-food stores",
    55: "Retail-auto dealers & gasoline stations",
    56: "Retail-apparel & accessory stores",
    57: "Retail-home furniture, furnishings & equipment stores",
    58: "Eating and drinking places",
    59: "Retail-miscellaneous retail",
    # Finance, insurance and real estate — out of the universe (PRD AC-02), named all the same
    60: "Depository institutions",
    61: "Nondepository credit institutions",
    62: "Security & commodity brokers, dealers, exchanges & services",
    63: "Insurance carriers",
    64: "Insurance agents, brokers, and service",
    65: "Real estate",
    67: "Holding and other investment offices",
    # Services
    70: "Hotels, rooming houses, camps & other lodging places",
    72: "Services-personal services",
    73: "Business services",
    75: "Services-automotive repair, services & parking",
    76: "Services-miscellaneous repair services",
    78: "Motion pictures",
    79: "Services-amusement & recreation services",
    80: "Services-health services",
    81: "Legal services",
    82: "Services-educational services",
    83: "Services-social services",
    86: "Services-membership organizations",
    87: "Services-engineering, accounting, research, management",
    # The SEC's 8880 and 8888 — depositary receipts, foreign governments — which the manual's group
    # 88 (private households) does not describe.
    88: "American depositary receipts and foreign governments",
    89: "Services-services, NEC",
    # Public administration and the unclassifiable
    97: "National security and international affairs",
    99: "Nonclassifiable establishments",
}


class Industry(BaseModel):
    """A SIC major group: its number and its name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group: int = Field(ge=0, le=99)
    name: str

    @property
    def label(self) -> str:
        """`35 Industrial and commercial machinery and computer equipment`."""
        return f"{self.group:02d} {self.name}"


def industry_of(sic: int | None) -> Industry | None:
    """The major group of a four-digit SIC code, or None when the SEC gives the company none."""
    if sic is None:
        return None
    group = sic // 100
    return Industry(group=group, name=MAJOR_GROUPS.get(group, f"SIC major group {group:02d}"))
