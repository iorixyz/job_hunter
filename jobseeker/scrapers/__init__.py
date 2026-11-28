"""Scraper registry."""

from __future__ import annotations

from typing import Dict, Type

from .amazon import AmazonScraper
from .apple import AppleScraper
from .asml import AsmlScraper
from .avature import HarmanScraper, SiemensScraper
from .base import BaseScraper, ScrapeResult
from .china import GarminCombinedScraper
from .google import GoogleScraper
from .icims import ShureScraper
from .jibe import BissellScraper, GarminScraper, KeysightScraper
from .meta import MetaScraper
from .oracle import DellScraper, EmersonScraper, NokiaScraper, TiScraper
from .pcsx import (EricssonScraper, HpScraper, MicrosoftScraper, PlexusScraper,
                   QualcommScraper)
from .phenom import AbbScraper, BoseScraper, PhilipsScraper, PmiScraper
from .sanmina import SanminaScraper
from .seagate import SeagateScraper
from .smartrecruiters import BoschScraper, WesternDigitalScraper
from .successfactors import CelesticaScraper, TeConnectivityScraper, TeradyneScraper
from .teamtailor import WsaScraper
from .suunto import SuuntoScraper
from .workday import (AirbusScraper, DysonScraper, FlexScraper, IntelScraper,
                      JabilScraper, LogitechScraper, NvidiaScraper,
                      SignifyScraper, SonosScraper, ZebraScraper)

SCRAPERS: Dict[str, Type[BaseScraper]] = {
    "ti": TiScraper,
    "apple": AppleScraper,
    "google": GoogleScraper,
    "nvidia": NvidiaScraper,
    "meta": MetaScraper,
    "amazon": AmazonScraper,
    "pmi": PmiScraper,
    "keysight": KeysightScraper,
    "garmin": GarminCombinedScraper,
    "suunto": SuuntoScraper,
    "asml": AsmlScraper,
    "qualcomm": QualcommScraper,
    "harman": HarmanScraper,
    "microsoft": MicrosoftScraper,
    "hp": HpScraper,
    "plexus": PlexusScraper,
    "bosch": BoschScraper,
    "westerndigital": WesternDigitalScraper,
    "teradyne": TeradyneScraper,
    "celestica": CelesticaScraper,
    "dell": DellScraper,
    "zebra": ZebraScraper,
    "sanmina": SanminaScraper,
    "siemens": SiemensScraper,
    "nokia": NokiaScraper,
    "dyson": DysonScraper,
    "seagate": SeagateScraper,
    "logitech": LogitechScraper,
    "bose": BoseScraper,
    "sonos": SonosScraper,
    "signify": SignifyScraper,
    "jabil": JabilScraper,
    "flex": FlexScraper,
    "te": TeConnectivityScraper,
    "emerson": EmersonScraper,
    "shure": ShureScraper,
    "wsaudiology": WsaScraper,
    "philips": PhilipsScraper,
    "bissell": BissellScraper,
    "intel": IntelScraper,
    "ericsson": EricssonScraper,
    "abb": AbbScraper,
    "airbus": AirbusScraper,
}

__all__ = ["SCRAPERS", "BaseScraper", "ScrapeResult"]
