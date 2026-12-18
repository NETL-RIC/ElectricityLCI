#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# model.py
#
##############################################################################
# DOCUMENTATION
##############################################################################
__doc__ = """

Changelog
---------
TODO: resume residual mix process handling.

2026-12-17:
-   Link up to the JSON-LD writer.
-   Begin residual mix handling (paused)
-   Add JSON cleanup post-process.

2026-12-16:
-   Implemented upstream process dictionary writer.
    This includes methods from upstream_dict.py and a few from
    process_dictionary_writer.py (e.g., process description and process
    documentation creation).

2026-12-15:
-   New build coal transport LCI method
-   Implement get upstream coal

2026-12-08:
-   Create class.
"""


##############################################################################
# REQUIRED MODULES
##############################################################################
import logging
from pathlib import Path
import time
from typing import Any, Union

import numpy as np
import pandas as pd

from electricitylci.config import Config
from electricitylci.data import DataManager
from electricitylci.dqi import add_temporal_correlation_score
from electricitylci.globals import COAL_BASIN_CODES
from electricitylci.globals import COAL_MINE_CODES
from electricitylci.globals import COAL_TRANSPORT_MODES
from electricitylci.globals import COAL_TYPE_CODES
from electricitylci.globals import ELCI_VERSION
from electricitylci.globals import GH_URL
from electricitylci.globals import NREL_REC_URL
from electricitylci.olca_jsonld_writer import clean_json
from electricitylci.olca_jsonld_writer import olca_unit
from electricitylci.olca_jsonld_writer import write as write_olca_jsonld
from electricitylci.utils import convert_factor
from electricitylci.utils import find_upstream_location
from electricitylci.utils import make_valid_version_num


##############################################################################
# CLASS DEFINITIONS
##############################################################################
class ModelManager:
    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Variables
    # ////////////////////////////////////////////////////////////////////////
    DQI_COLS = [
        "DataCollection",
        "TemporalCorrelation",
        "GeographicalCorrelation",
        "TechnologicalCorrelation",
        "DataReliability",
    ]
    '''list : Data quality indicator columns.'''

    EXCHANGE_DQ_SYSTEM: dict[str, str] = {
        "@type": "DQSystem",
        "@id": "d13b2bc4-5e84-4cc8-a6be-9101ebb252ff",
        "name": "US EPA - Flow Pedigree Matrix",
    }
    '''dict : The US EPA Flow Pedigree Matrix data quality system.'''

    FUEL_CATEGORY_MAP: dict[str, str] = {
        "COAL": (
            "21: Mining, Quarrying, and Oil and Gas Extraction/"
            "2121: Coal Mining"
        ),
        "GAS": (
            "22: Utilities/"
            "2212: Natural Gas Distribution"
        ),
        "OIL": (
            "31-33: Manufacturing/"
            "3241: Petroleum and Coal Products Manufacturing"
        ),
        "NUCLEAR": (
            "31-33: Manufacturing/"
            "3251: Basic Chemical Manufacturing"
        ),
        "CONSTRUCTION": (
            "23: Construction/"
            "2371: Utility System Construction"
        ),
        "WIND_CONSTRUCTION": (
            "23: Construction/"
            "2371: Utility System Construction"
        ),
        "SOLARPV_CONSTRUCTION": (
            "23: Construction/"
            "2371: Utility System Construction"
        ),
        "SOLARTHERM_CONSTRUCTION": (
            "23: Construction/"
            "2371: Utility System Construction"
        ),
    }
    '''dict : eLCI fuel to openLCA category map.'''

    OLCA_TO_METADATA = {
        "timeDescription": "TemporalDescription",
        "validUntil": "End_date",
        "validFrom": "Start_date",
        "technologyDescription": "TechnologyDescription",
        "dataCollectionDescription": "DataCollectionPeriod",
        "completenessDescription": "DataCompleteness",
        "dataSelectionDescription": "DataSelection",
        "reviewDetails": "DatasetOtherEvaluation",
        "dataTreatmentDescription": "DataTreatment",
        "inventoryMethodDescription": "LCIMethod",
        "modelingConstantsDescription": "ModelingConstants",
        "reviewer": "Reviewer",
        "samplingDescription": "SamplingProcedure",
        "sources": "Sources",
        "restrictionsDescription": "AccessUseRestrictions",
        "copyright": None,
        "creationDate": None,
        "dataDocumentor": "DataDocumentor",
        "dataGenerator": "DataGenerator",
        "dataSetOwner": "DatasetOwner",
        "intendedApplication": "IntendedApplication",
        "projectDescription": "ProjectDescription",
        "publication": None,
        "geographyDescription": None,
        "exchangeDqSystem": None,
        "dqSystem": None,
        "dqEntry": None
    }
    '''dict : Keys are olca-schema fields and values are YAML metadata keys.'''

    PROCESS_DQ_SYSTEM: dict[str, str] = {
        "@type": "DQSystem",
        "@id": "70bf370f-9912-4ec1-baa3-fbd4eaf85a10",
        "name": "US EPA - Process Pedigree Matrix",
    }
    '''dict : The US EPA Process Pedigree Matrix data quality system.'''

    REF_FLOWS: dict[str, dict[str, str]] = {
        "GAS": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "natural gas, through transmission",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "22: Utilities/"
                "2212: Natural Gas Distribution"
            ),
        },
        "COAL": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "coal, processed, at mine",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "21: Mining, Quarrying, and Oil and Gas Extraction/"
                "2121: Coal Mining"
            ),
        },
        "OIL": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "petroleum fuel, through transportation",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "31-33: Manufacturing/"
                "3241: Petroleum and Coal Products Manufacturing"
            ),
        },
        "Coal transport": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "coal, transported",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "21: Mining, Quarrying, and Oil and Gas Extraction/"
                "2121: Coal Mining"
            ),
        },
        "NUCLEAR": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "nuclear fuel, through transportation",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "31-33: Manufacturing/"
                "3251: Basic Chemical Manufacturing"
            ),
        },
        "CONSTRUCTION": {
            "flowType": "PRODUCT_FLOW",
            "flowProperties": "",
            "name": "power plant construction",
            "id": "",
            "category": (
                "Technosphere Flows/"
                "23: Construction/"
                "2371: Utility System Construction"
            ),
        },
    }
    '''dict : Upstream reference flows by fuel/category type.'''

    REGIONAL_SUMMARY_COLS = [
        "FuelCategory",
        "stage_code",
        "FlowName",
        "FlowUUID",
        "Compartment",
        "ElementaryFlowPrimeContext",
        "Unit",
        "input",
        "Balancing Authority Name",
        "quantity",
        "FlowAmount",
        "scen_name",
        "emission_factor",
    ]
    '''list : Summary columns names referenced in ``_summarize_upstream_flows``.'''

    VALID_FUEL_CATS=[
        "default",
        "all", # Canada generation process metadata
        "biomass",
        "nuclear_upstream",
        "geothermal",
        "hydro",
        "solar",
        "solarthermal",
        "wind",
        "consumption_mix",
        "distribution_mix",
        "generation_mix",
        "coal_upstream",
        "gas_upstream",
        "oil_upstream",
        "coal_transport_upstream",
        "construction_upstream",
        # Issue #150
        "solarpv_construction_upstream",
        "solartherm_construction_upstream",
        "wind_construction_upstream",
    ]
    '''list : List of valid fuel categories found in the process metadata YAML.'''

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Initialization
    # ////////////////////////////////////////////////////////////////////////
    def __init__(self, data_input: Union[str, DataManager]):
        if isinstance(data_input, DataManager):
            self.data = data_input
        elif isinstance(data_input, str):
            config = Config.from_yaml(data_input)
            self.data = DataManager(config)
        else:
            raise TypeError(
                "ModelManager requires a valid model name string or "
                "DataManager instance."
            )

        self.logger = logging.getLogger(__name__)

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Properties
    # ////////////////////////////////////////////////////////////////////////
    @property
    def config(self):
        """Provide direct access to DataManager configuration instance."""
        return self.data.config

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Static Methods
    # ////////////////////////////////////////////////////////////////////////
    @staticmethod
    def _gap_fill_missing_transport_plants(transport_df: pd.DataFrame,
                                           coal_input_eia: pd.DataFrame,
                                           ) -> pd.DataFrame:
        """Fill plants present in mining LCI but absent from transport LCI using U.S. average."""
        out = transport_df.copy()
        out["plant_id"] = (
            out["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        )
        if out.empty:
            return out

        eia_plant_qty = (
            coal_input_eia.assign(
                _pid=lambda d: d["plant_id"].astype("string").str.strip(),
                _qty=lambda d: pd.to_numeric(d["quantity"], errors="coerce").fillna(0.0),
            )
            .groupby("_pid", as_index=False)["_qty"]
            .sum()
        )
        qty_lookup = dict(zip(eia_plant_qty["_pid"], eia_plant_qty["_qty"]))

        # Build template from the first transport plant's flow profile scaled
        # to unit quantity.
        first_plant = out["plant_id"].dropna().iloc[0]
        template = out[out["plant_id"] == first_plant].copy()
        template_qty = float(pd.to_numeric(template["quantity"], errors="coerce").iloc[0] or 1.0)
        if template_qty == 0.0:
            template_qty = 1.0
        unit_template = template.copy()
        unit_template["FlowAmount"] = (
            pd.to_numeric(unit_template["FlowAmount"], errors="coerce").fillna(0.0)
            / template_qty
        )

        existing_plants = set(out["plant_id"].dropna().astype(str))
        missing_plants = [pid for pid in qty_lookup if pid not in existing_plants]
        if not missing_plants:
            logging.info("All coal plants accounted for.")
            return out

        logging.info(
            f"There are {len(missing_plants)} coal plants without transportation LCI; "
            "gap-filling with U.S. average transportation LCI."
        )

        # Check for any inventory plants that don't have transportation LCI.
        # NOTE: This should not occur unless the LCI vintage years are
        #       mis-matched.
        # TODO: This is not quite the same as creating the U.S. average
        #       inventory for missing plants (see `get_2023_ave_coal_transport`
        #       in coal_upstream.py).
        fill_frames: list[pd.DataFrame] = []
        for pid in missing_plants:
            plant_qty = float(qty_lookup.get(pid, 0.0))
            filled = unit_template.copy()
            filled["plant_id"] = pd.Series(
                [pid] * len(filled), index=filled.index, dtype="string[pyarrow]"
            )
            filled["quantity"] = plant_qty
            filled["FlowAmount"] = filled["FlowAmount"] * plant_qty
            fill_frames.append(filled)

        return pd.concat([out, *fill_frames], ignore_index=True, sort=False)

    @staticmethod
    def _is_missing(val: object) -> bool:
        """Return True for None, pd.NA, or float NaN scalars."""
        return DataManager._is_missing(val)

    @staticmethod
    def _proxy_coal_codes(scenario: str,
                          available_inventory_codes: list[str],
                          ) -> list[str]:
        """Resolve proxy coal source codes for an unmapped EIA coal scenario."""
        parts = scenario.split("-")
        if len(parts) != 3:
            logging.warning(
                f"Unexpected coal scenario format '{scenario}'; skipping proxy.")
            return []

        basin, coal_type, mine_type = parts
        coal_mine = f"{coal_type}-{mine_type}"
        basin_coal = f"{basin}-{coal_type}"

        if scenario == "PRB-B-S":
            # Proxy subbituminous for bituminous surface mining
            return [c for c in available_inventory_codes if c == "PRB-S-S"]
        if coal_type == "W":
            # Waste coals are not currently supported.
            return ["MISSING"]
        if basin == "IMP":
            # The imports, find all matching coal and mine scenarios
            return [c for c in available_inventory_codes if coal_mine in c]
        if mine_type == "P":
            # Processing scenarios, find all matching region and coal types
            return [c for c in available_inventory_codes if basin_coal in c]
        if mine_type in ("U", "S") and coal_type in ("S", "B"):
            # Use U.S. average for non-waste coal surface and underground mines
            target_pairs = ("B-U", "S-U") if mine_type == "U" else ("B-S", "S-S")
            return [
                c
                for c in available_inventory_codes
                if any(pair in c for pair in target_pairs)
            ]
        return [c for c in available_inventory_codes if coal_mine in c]

    @staticmethod
    def _weighted_flow_averages(target_df: pd.DataFrame,
                                value_col: str = "Results",
                                weight_col: str = "quantity",
                                ) -> pd.DataFrame:
        """Compute quantity-weighted mean emission factor per FlowUUID."""
        if target_df.empty:
            return pd.DataFrame(columns=["FlowUUID", value_col])

        clean = target_df[["FlowUUID", value_col, weight_col]].copy()
        clean[value_col] = pd.to_numeric(clean[value_col], errors="coerce")
        clean[weight_col] = pd.to_numeric(clean[weight_col], errors="coerce")
        clean = clean.dropna(subset=["FlowUUID", value_col, weight_col])
        clean = clean[clean[weight_col] > 0]

        if clean.empty:
            return pd.DataFrame(columns=["FlowUUID", value_col])

        clean["_weighted_val"] = clean[value_col] * clean[weight_col]
        grouped = clean.groupby("FlowUUID", as_index=False, dropna=False).agg(
            _weighted_sum=("_weighted_val", "sum"),
            _weight_sum=(weight_col, "sum"),
        )
        grouped[value_col] = np.where(
            grouped["_weight_sum"] > 0,
            grouped["_weighted_sum"] / grouped["_weight_sum"],
            np.nan,
        )
        return grouped[["FlowUUID", value_col]]

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Private Methods
    # ////////////////////////////////////////////////////////////////////////
    def _attach_transport_metadata_and_dqi(self,
                                       df: pd.DataFrame,
                                       target_year: int,
                                       ) -> pd.DataFrame:
        """Attach common transport LCI metadata and DQI columns."""
        out = df.copy()
        out["plant_id"] = (
            out["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        )
        out["coal_source_code"] = (
            out["coal_source_code"]
            .astype("string")
            .str.strip()
            .astype("string[pyarrow]")
        )
        out["quantity"] = pd.to_numeric(
            out["quantity"], errors="coerce").astype("float64")
        out["FlowAmount"] = pd.to_numeric(
            out["FlowAmount"], errors="coerce").astype("float64")

        out["Source"] = pd.Series(
            ["Transportation"] * len(out), index=out.index, dtype="string[pyarrow]"
        )
        out["ElementaryFlowPrimeContext"] = pd.Series(
            ["emission"] * len(out), index=out.index, dtype="string[pyarrow]"
        )
        out["FlowType"] = pd.Series(
            ["ELEMENTARY_FLOW"] * len(out), index=out.index, dtype="string[pyarrow]"
        )
        out["input"] = pd.Series(
            [False] * len(out), index=out.index, dtype="bool[pyarrow]"
        )

        # 2016 baseline vintage for temporal correlation; target_year for
        # output Year
        base_vintage = 2016
        out["Year"] = int(target_year)
        out["DataReliability"] = 3
        out["TemporalCorrelation"] = add_temporal_correlation_score(
            pd.Series([base_vintage] * len(out), index=out.index),
            self.config.electricity_lci_target_year,
        )
        out["GeographicalCorrelation"] = 1
        out["TechnologicalCorrelation"] = 1
        out["DataCollection"] = 1
        return out

    def _build_process_description(self, process_type: str = "fossil") -> str:
        """Create openLCA process description using model config context."""
        metadata = self.data.load_process_metadata()

        resolved_type = process_type
        if resolved_type not in self.VALID_FUEL_CATS:
            self.logger.warning(
                "Invalid process_type (%s), using default", resolved_type
            )
            resolved_type = "default"

        subkey = (
            "replace_egrid"
            if bool(getattr(self.config, "replace_egrid", False))
            else "use_egrid"
        )
        if resolved_type == "gas_upstream":
            ng_year = getattr(self.config, "ng_model_year", "")
            subkey = f"NGI_{ng_year}"

        key = "Description"
        try:
            desc_string = self._resolve_metadata_value(
                metadata, resolved_type, subkey, key)
        except KeyError as e:
            self.logger.info(f"{e}")
            desc_text = ""
        else:
            self.logger.debug(
                f"Process description found ({type(desc_string)}) for "
                f"{resolved_type}, {subkey}, {key}"
            )
            # Some metadata entries are lists of strings, so concatenate them
            if isinstance(desc_string, (list, tuple)):
                desc_text = "\n".join(
                    str(part).strip()
                    for part in desc_string
                    if not self._is_missing(part) and str(part).strip()
                )
            elif self._is_missing(desc_string):
                desc_text = ""
            else:
                desc_text = str(desc_string)

        model_name = str(getattr(self.config, "model_name", "default"))
        combined = (
            f"{desc_text.rstrip()} "
            f"This process was created with ElectricityLCI ({GH_URL}) "
            f"version {ELCI_VERSION} using the {model_name} configuration."
        )
        return combined.strip()

    def _build_process_documentation(self,
                                     process_type: str = "default"
                                     ) -> dict[str, Any]:
        """Create an openLCA ``processDocumentation`` dictionary for ``process_type``."""
        metadata = self.data.load_process_metadata()
        resolved_type = process_type
        if resolved_type not in self.VALID_FUEL_CATS:
            self.logger.info(
                "Invalid process type, '%s', using 'default'",
                resolved_type,
            )
            resolved_type = "default"

        if bool(getattr(self.config, "replace_egrid", False)):
            subkey = "replace_egrid"
        else:
            subkey = "use_egrid"

        if resolved_type == "gas_upstream":
            subkey = f"NGI_{getattr(self.config, 'ng_model_year', '')}"
        elif resolved_type in ("wind", "solarthermal", "solar"):
            subkey = f"LCI_{getattr(self.config, 'renewable_vintage', '')}"

        doc: dict[str, Any] = {}
        for olca_key, meta_key in self.OLCA_TO_METADATA.items():
            if meta_key is None:
                continue
            self.logger.debug("Looking for metadata %s", meta_key)
            doc[olca_key] = self._resolve_metadata_value(
                metadata=metadata,
                process_type=resolved_type,
                subkey=subkey,
                key=meta_key,
            )

        if not doc.get("validUntil"):
            year_range = self.data.generation_years()
            if resolved_type in ("generation_mix", "distribution_mix"):
                eia_year = getattr(self.config, "eia_gen_year", None)
                year_range = [int(eia_year)] if eia_year is not None else year_range
            elif resolved_type == "consumption_mix":
                trading_year = getattr(self.config, "NETL_IO_trading_year", None)
                year_range = (
                    [int(trading_year)] if trading_year is not None else year_range
                )

            if year_range:
                doc["validUntil"] = f"12/31/{max(year_range)}"
                doc["validFrom"] = f"1/1/{min(year_range)}"

        sources_val = doc.get("sources")
        if isinstance(sources_val, dict):
            doc["sources"] = list(sources_val.values())

        doc["copyright"] = False
        doc["creationDate"] = time.time()
        doc["publication"] = ""
        doc["geographyDescription"] = ""
        doc["exchangeDqSystem"] = self._get_exchange_dq_system()
        doc["dqSystem"] = self._get_process_dq_system()
        doc["dqEntry"] = "(2;4)"
        doc["description"] = self._build_process_description(resolved_type)

        return doc

    def _build_residual_mix_description(self) -> str:
        """Assemble the residual mix methodology note from model configuration."""
        gen_year = getattr(self.config, "eia_gen_year", "")
        weight_method = getattr(self.config, "rem_weight_method", None)
        neg_method = getattr(self.config, "neg_rem_method", None)

        parts = [
            "Electricity generation mixes updated to reflect residual grid "
            "mix based on NLR's Status and Trends in the Voluntary Market "
            f"for sales in year {gen_year} ({NREL_REC_URL})."
        ]

        if weight_method == "count":
            parts.append(
                "The balancing authority residual mix is based on a facility "
                "count weighting method of state-level REC sales where excess REC"
            )
        elif weight_method == "gen":
            parts.append(
                "The balancing authority residual mix is based on a weighting "
                "method of facility-level generation using state-level REC sales "
                "where excess REC"
            )

        if neg_method == "zero":
            parts.append(
                "generation amounts (MWh) are ignored (i.e., assumed zero; "
                "accounts for all available renewable generation)."
            )
        elif neg_method == "keep":
            parts.append(
                "generation amounts (MWh) are subtracted from non-renewable "
                "sources, assuming that some renewable energy may be provided from "
                "a non-renewable fuel category (e.g., mixed/other fuels)."
            )

        return " ".join(parts)

    def _exchange_table_creation_output(self, data: pd.Series) -> dict:
        """Create an openLCA-schema formatted exchange dictionary."""
        # Issue 296 - changes to get data quality scores into final dicts.
        # To make sure something makes it in and to guard against possible
        # missing entries, we'll try adding the entry using the expected keys
        # and if that fails, give the worst dqi score of (5;5;5;5;5).
        if all(
            key in data.index and not self._is_missing(data[key]) for key in self.DQI_COLS
        ):
            dq_entry = "(" + ";".join(str(data[key]) for key in self.DQI_COLS) + ")"
        else:
            dq_entry = "(5;5;5;5;5)"

        unit_str = "" if self._is_missing(data.get("Unit")) else str(data["Unit"])

        return {
            "internalId": "",
            "@type": "Exchange",
            "avoidedProduct": False,
            "flow": self._flow_table_creation(data),
            "flowProperty": "",
            "input": bool(data["input"]),
            "quantitativeReference": False,
            "baseUncertainty": "",
            "provider": "",
            "amount": float(data["emission_factor"]),
            "amountFormula": "",
            "unit": olca_unit(unit_str),
            "dqEntry": dq_entry,
            "pedigreeUncertainty": "",
        }

    def _exchange_table_creation_ref(self, fuel_type: str) -> dict:
        """Build the quantitative reference exchange dictionary for an upstream process."""
        exchange: dict = {
            "internalId": "",
            "@type": "Exchange",
            "avoidedProduct": False,
            "flow": None,
            "unit": None,
            "amount": 1.0,
            "flowProperty": "",
            "input": False,
            "quantitativeReference": True,
            "baseUncertainty": "",
            "provider": "",
            "amountFormula": "",
        }

        if fuel_type == "COAL":
            exchange["flow"] = dict(self.REF_FLOWS["COAL"])
            exchange["unit"] = olca_unit("sh tn")
        elif fuel_type == "GAS":
            exchange["flow"] = dict(self.REF_FLOWS["GAS"])
            exchange["unit"] = olca_unit("MJ")
        elif fuel_type == "OIL":
            exchange["flow"] = dict(self.REF_FLOWS["OIL"])
            exchange["unit"] = olca_unit("MJ")
        elif fuel_type == "Coal transport":
            exchange["flow"] = dict(self.REF_FLOWS["Coal transport"])
            exchange["unit"] = olca_unit("kg*km")
        elif fuel_type == "NUCLEAR":
            exchange["flow"] = dict(self.REF_FLOWS["NUCLEAR"])
            exchange["unit"] = olca_unit("MWh")
        elif fuel_type == "GEOTHERMAL":
            logging.warning("Undefined geothermal flow")
            exchange["unit"] = olca_unit("MWh")
        elif fuel_type == "SOLAR":
            logging.warning("Undefined solar flow")
            exchange["unit"] = olca_unit("Item(s)")
        elif fuel_type == "WIND":
            logging.warning("Undefined wind flow")
            exchange["unit"] = olca_unit("Item(s)")
        elif "CONSTRUCTION" in fuel_type:
            exchange["flow"] = dict(self.REF_FLOWS["CONSTRUCTION"])
            exchange["unit"] = olca_unit("Item(s)")
        else:
            raise ValueError(f"Unsupported fuel_type '{fuel_type}' for reference exchange.")

        return exchange

    def _flow_table_creation(self, data: pd.Series) -> dict:
        """Create an openLCA-schema dictionary for an exchange flow."""
        explicit_flow_type = data.get("FlowType")
        if not self._is_missing(explicit_flow_type) and str(explicit_flow_type).strip():
            flow_type = str(explicit_flow_type).strip()
        else:
            comp_raw = "" if self._is_missing(data.get("Compartment")) else str(data["Compartment"])
            comp_lower = comp_raw.lower()
            prime_ctx = (
                ""
                if self._is_missing(data.get("ElementaryFlowPrimeContext"))
                else str(data["ElementaryFlowPrimeContext"]).strip().lower()
            )

            if "emission" in comp_raw or "resource" in comp_raw:
                flow_type = "ELEMENTARY_FLOW"
            elif "technosphere" in comp_lower or "valuable" in comp_lower:
                flow_type = "PRODUCT_FLOW"
            elif prime_ctx == "technosphere":
                flow_type = "PRODUCT_FLOW"
            elif "waste" in comp_lower:
                flow_type = "WASTE_FLOW"
            else:
                flow_type = "ELEMENTARY_FLOW"

        comp = "" if self._is_missing(data.get("Compartment")) else str(data["Compartment"])
        if flow_type == "ELEMENTARY_FLOW" and comp != "":
            comp = comp.removeprefix("Elementary Flows/")
            if "emission" in comp or "resource" in comp:
                category = f"Elementary flows/{comp}"
            else:
                category = f"Elementary flows/emission/{comp}"
        elif flow_type == "PRODUCT_FLOW" and comp != "":
            category = (
                comp if comp.startswith("Technosphere Flows/") else f"Technosphere Flows/{comp}"
            )
        elif flow_type == "WASTE_FLOW":
            category = "Waste flows/"
        else:
            category = (
                "22: Utilities/"
                "2211: Electric Power Generation, Transmission and Distribution"
            )

        # Cutoff flow name at length 255
        flow_name = "" if self._is_missing(data.get("FlowName")) else str(data["FlowName"])[:255]
        flow_uuid = "" if self._is_missing(data.get("FlowUUID")) else str(data["FlowUUID"])

        return {
            "flowType": flow_type,
            "flowProperties": "",
            "name": flow_name,
            "id": flow_uuid,
            "category": category,
        }

    def _format_upstream_process_name_and_ref(self,
                                              fuel_type: str,
                                              stage_code: str,
                                              basin_inv: dict[str, str],
                                              coal_type_inv: dict[str, str],
                                              mine_type_inv: dict[str, str],
                                              ) -> tuple[str, dict, str]:

        """Return (process_name, reference_exchange, process_category_key)."""
        if fuel_type == "COAL" and stage_code not in COAL_TRANSPORT_MODES:
            # Coal mining.
            basin_code, type_code, mine_code = stage_code.split("-")
            name = (
                "coal extraction and processing - "
                f"{basin_inv[basin_code]}, {coal_type_inv[type_code]}, {mine_type_inv[mine_code]}"
            )
            return name, self._exchange_table_creation_ref(fuel_type), fuel_type

        if fuel_type == "COAL" and stage_code in COAL_TRANSPORT_MODES:
            # Coal transport.
            return (
                f"coal transport - {stage_code}",
                self._exchange_table_creation_ref("Coal transport"),
                "coal_transport",
            )

        if fuel_type == "GAS":
            return (
                f"natural gas extraction, processing, and transport - {stage_code}",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if fuel_type == "OIL":
            prefix, padd = stage_code.split("_", maxsplit=1)
            return (
                f"petroleum extraction and processing - {prefix} PADD {padd}",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if fuel_type == "NUCLEAR":
            return (
                "nuclear fuel extraction, processing, and transport",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if fuel_type == "GEOTHERMAL":
            return (
                f"geothermal upstream and operation - {stage_code}",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if fuel_type == "SOLAR":
            return (
                f"solar photovoltaic upstream and operation - {stage_code}",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if fuel_type == "WIND":
            return (
                f"wind upstream and operation - {stage_code}",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        if "CONSTRUCTION" in fuel_type:
            return (
                f"power plant construction - {stage_code} - US Average",
                self._exchange_table_creation_ref(fuel_type),
                fuel_type,
            )

        raise ValueError(
            f"Unsupported FuelCategory '{fuel_type}' for stage_code '{stage_code}'."
        )

    def _get_exchange_dq_system(self) -> dict[str, str]:
        """Return the openLCA exchange data quality system descriptor."""
        return dict(self.EXCHANGE_DQ_SYSTEM)

    def _get_process_dq_system(self) -> dict[str, str]:
        """Return the openLCA process data quality system descriptor."""
        return dict(self.PROCESS_DQ_SYSTEM)

    def _process_table_creation_gen(self,
                                    process_name: str,
                                    exchanges_list: list[dict],
                                    fuel_type: str,
                                    ) -> dict:
        """Generate an openLCA-schema formatted dictionary for a Process."""
        category_key = "COAL" if fuel_type == "coal_transport" else fuel_type
        if category_key not in self.FUEL_CATEGORY_MAP:
            raise KeyError(
                f"Unsupported fuel_type '{fuel_type}' for openLCA process category."
            )

        upstream_type = f"{fuel_type.lower()}_upstream"
        self.logger.debug(f"passing {upstream_type} to process_doc_creation")

        return {
            "@type": "Process",
            "allocationFactors": "",
            "defaultAllocationMethod": "",
            "exchanges": exchanges_list,
            "location": find_upstream_location(process_name, fuel_type),
            "parameters": "",
            "processDocumentation": self._build_process_documentation(
                upstream_type
            ),
            "processType": "LCI_RESULT",
            "name": process_name,
            "category": self.FUEL_CATEGORY_MAP[category_key],
            "description": self._build_process_description(upstream_type),
            "version": self._resolve_model_version(),
        }

    def _resolve_coal_mining_flows(self,
                                   coal_input_eia: pd.DataFrame,
                                   coal_mining_inventory: pd.DataFrame,
                                   target_year: int,
                                   ) -> pd.DataFrame:
        """Join EIA coal consumption with mining LCI (direct + proxy gap-filled) in kg."""
        eia_df = coal_input_eia.copy()
        eia_df["plant_id"] = (
            eia_df["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        )
        eia_df["coal_source_code"] = (
            eia_df["coal_source_code"]
            .astype("string")
            .str.strip()
            .astype("string[pyarrow]")
        )
        eia_df["quantity"] = pd.to_numeric(
            eia_df["quantity"], errors="coerce").astype("float64")

        inv_df = coal_mining_inventory.copy()
        inv_df["Coal Code"] = (
            inv_df["Coal Code"].astype("string").str.strip().astype("string[pyarrow]")
        )
        inv_df["Results"] = pd.to_numeric(
            inv_df["Results"], errors="coerce").astype("float64")

        eia_scens = [
            str(s) for s in eia_df["coal_source_code"].dropna().unique()]
        inv_scens = [str(s) for s in inv_df["Coal Code"].dropna().unique()]
        missing_scens = [s for s in eia_scens if s not in set(inv_scens)]
        self.logger.info(
            f"Addressing {len(missing_scens)} missing coal scenarios."
        )

        known_eia = eia_df[~eia_df["coal_source_code"].isin(missing_scens)]
        existing_merged = known_eia.merge(
            inv_df,
            left_on="coal_source_code",
            right_on="Coal Code",
            how="left",
        )

        flow_cols = [
            "FlowUUID",
            "Compartment",
            "FlowType",
            "FlowName",
            "Unit",
            "input",
            "ElementaryFlowPrimeContext",
        ]
        available_flow_cols = [c for c in flow_cols if c in inv_df.columns]
        inventory_flow_info = inv_df[available_flow_cols].drop_duplicates("FlowUUID")

        proxy_frames: list[pd.DataFrame] = []
        for scen in missing_scens:
            proxy_codes = self._proxy_coal_codes(scen, inv_scens)
            if proxy_codes == ["MISSING"]:
                logging.info(f"Skipping waste scenario for {scen}.")
                continue
            if not proxy_codes:
                logging.warning(f"Failed to find proxy process for coal scenario, {scen}.")
                continue

            logging.info(f"Found {len(proxy_codes)} proxy scenarios for {scen}.")
            matched_rows = existing_merged[
                existing_merged["coal_source_code"].isin(proxy_codes)
            ]
            wtd_flows = self._weighted_flow_averages(
                matched_rows, value_col="Results", weight_col="quantity"
            )
            if not wtd_flows.empty:
                wtd_flows["Coal Code"] = scen
                wtd_flows = wtd_flows.merge(
                    inventory_flow_info, on="FlowUUID", how="left"
                )
                proxy_frames.append(wtd_flows)

        if proxy_frames:
            missing_scens_df = pd.concat(proxy_frames, ignore_index=True)
            missing_eia = eia_df[eia_df["coal_source_code"].isin(missing_scens)]
            missing_merged = missing_eia.merge(
                missing_scens_df,
                left_on="coal_source_code",
                right_on="Coal Code",
                how="left",
            )
            combined = pd.concat([existing_merged, missing_merged], ignore_index=True, sort=False)
        else:
            combined = existing_merged.copy()

        short_ton_to_kg = convert_factor("short_ton", "kg")
        combined["FlowAmount"] = (
            pd.to_numeric(combined["Results"], errors="coerce")
            * pd.to_numeric(combined["quantity"], errors="coerce")
            * short_ton_to_kg
        ).astype("float64")

        combined["Source"] = pd.Series(
            ["Mining"] * len(combined), index=combined.index, dtype="string[pyarrow]"
        )
        combined["Year"] = int(target_year)

        # Data quality indicators anchored to the 2016 emissions inventory
        # vintage.
        vintage_series = pd.Series([2016] * len(combined), index=combined.index)
        combined["DataReliability"] = 3
        combined["TemporalCorrelation"] = add_temporal_correlation_score(
            vintage_series, self.config.electricity_lci_target_year
        )
        combined["GeographicalCorrelation"] = 1
        combined["TechnologicalCorrelation"] = 1
        combined["DataCollection"] = 1

        output_cols = [
            "plant_id",
            "coal_source_code",
            "quantity",
            "FlowName",
            "FlowAmount",
            "Compartment",
            "input",
            "Source",
            "FlowUUID",
            "ElementaryFlowPrimeContext",
            "Unit",
            "FlowType",
            "Year",
            "DataReliability",
            "TemporalCorrelation",
            "GeographicalCorrelation",
            "TechnologicalCorrelation",
            "DataCollection",
        ]
        present_cols = [c for c in output_cols if c in combined.columns]
        return combined[present_cols].reset_index(drop=True)

    def _resolve_metadata_value(self,
                                metadata: dict[str, Any],
                                process_type: str,
                                subkey: str,
                                key: str,
                                ) -> Any:
        """Look up ``key`` across process, process+subkey, default, and default+subkey."""
        proc_entry = metadata.get(process_type)
        if isinstance(proc_entry, dict):
            if key in proc_entry and not self._is_missing(proc_entry[key]):
                return proc_entry[key]
            self.logger.debug(
                "Failed key (%s) for %s, trying subkey: %s",
                key,
                process_type,
                subkey,
            )
            sub_entry = proc_entry.get(subkey)
            if isinstance(sub_entry, dict) and key in sub_entry:
                return sub_entry[key]
            self.logger.debug(
                "Failed subkey, likely no entry in metadata for %s:%s",
                process_type,
                key,
            )
        else:
            self.logger.debug(
                "Failed first key, likely no metadata defined for %s",
                process_type,
            )

        default_entry = metadata.get("default")
        if isinstance(default_entry, dict):
            if key in default_entry and not self._is_missing(default_entry[key]):
                return default_entry[key]
            self.logger.debug("Failed default key; looking at subkey")
            default_sub = default_entry.get(subkey)
            if isinstance(default_sub, dict) and key in default_sub:
                return default_sub[key]

        raise KeyError(
            f"Metadata key '{key}' not found for process_type='{process_type}' or 'default'."
        )

    def _resolve_model_version(self) -> str:
        """Return a valid openLCA version string from config."""
        return make_valid_version_num(ELCI_VERSION or "1.0.0")

    def _resolve_jsonld_output_path(self,
                                    output_path: Path | str | None = None,
                                    ) -> Path:
        """Resolve the destination openLCA JSON-LD zip path from argument or config."""
        if output_path is not None:
            return Path(output_path)

        raw_name = getattr(self.config, "namestr", None)
        if not raw_name:
            raise ValueError(
                "No JSON-LD output path provided and 'namestr' is not set on config."
            )
        return Path(raw_name)

    def _resolve_rem_output_csv(self):
        """Return the file path to the optional residual electricity mix CSV."""
        out_name = (
            f"res-mix_{self.config.eia_gen_year}"
            f"_rec-{self.config.neg_rem_method}"
            f"_agg-{self.config.rem_weight_method}.csv"
        )
        out_dir = self.data.get_output_dir()
        return out_dir / out_name

    def _summarize_upstream_flows(self,
                                  merged: pd.DataFrame,
                                  ) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
        """Aggregate per-plant flows first, then compute US-average and regional factors."""
        work = merged.copy()
        work["FlowAmount"] = work["FlowAmount"].astype("float64")
        work["quantity"] = work["quantity"].astype("float64")
        work["plant_id"] = work["plant_id"].astype("int32")

        per_plant = work.groupby(
            by=[
                "FuelCategory",
                "stage_code",
                "FlowName",
                "FlowUUID",
                "Compartment",
                "ElementaryFlowPrimeContext",
                "plant_id",
                "Unit",
                "input",
            ],
            as_index=False,
        ).agg({"FlowAmount": "sum", "quantity": "mean"})

        const_mask = per_plant["FuelCategory"].astype("string").str.contains(
            "CONSTRUCTION", regex=False, na=False
        )
        const_df = per_plant.loc[const_mask].copy()
        if const_df.empty:
            regional_summary = pd.DataFrame(columns=self.REGIONAL_SUMMARY_COLS)
            plant_dict: dict[int, str] = {}
        else:
            regional_per_plant, plant_dict = (
                self.data.add_balancing_authorities_to_plants(
                    const_df,
                    "plant_id",
                    self.config.eia_gen_year,
                )
            )
            if regional_per_plant.empty or "Balancing Authority Name" not in regional_per_plant.columns:
                regional_summary = pd.DataFrame(
                    columns=self.REGIONAL_SUMMARY_COLS)
            else:
                regional_summary = regional_per_plant.groupby(
                    by=[
                        "FuelCategory",
                        "stage_code",
                        "FlowName",
                        "FlowUUID",
                        "Compartment",
                        "ElementaryFlowPrimeContext",
                        "Unit",
                        "input",
                        "Balancing Authority Name",
                    ],
                    as_index=False,
                ).agg({"quantity": "sum", "FlowAmount": "sum"})
                regional_summary["scen_name"] = (
                    regional_summary["stage_code"]
                    + " - "
                    + regional_summary["Balancing Authority Name"]
                )
                regional_summary["emission_factor"] = (
                    regional_summary["FlowAmount"] / regional_summary["quantity"]
                )
                regional_summary = regional_summary.dropna(
                    subset=["emission_factor"])

        us_summary = per_plant.groupby(
            by=[
                "FuelCategory",
                "stage_code",
                "FlowName",
                "FlowUUID",
                "Compartment",
                "ElementaryFlowPrimeContext",
                "Unit",
                "input",
            ],
            as_index=False,
        ).agg({"quantity": "sum", "FlowAmount": "sum"})
        us_summary["emission_factor"] = (
            us_summary["FlowAmount"] / us_summary["quantity"]
        )
        us_summary = us_summary.dropna(subset=["emission_factor"])

        return us_summary, regional_summary, plant_dict

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Public Methods
    # ////////////////////////////////////////////////////////////////////////
    def add_residual_mixes(self,
                           json_path: Path | str | None = None,
                           ) -> None:
        """Generate residual mix data and append ``_residual_mix`` processes to JSON-LD."""
        if not bool(getattr(self.config, "add_residual_mix", False)):
            self.logger.info("Residual mix processes are not created.")
            return

        rem_text = self._build_residual_mix_description()
        output_csv = self._resolve_rem_output_csv()
        rem_df = self.data.get_rem(to_save=output_csv)

        target_path = self._resolve_jsonld_output_path(json_path)
        if json_path is not None:
            self.logger.info("Adding residual processes to %s", target_path)

        # TODO: create this method.
        self.build_residual_processes(target_path, rem_df, rem_text)

    def build_coal_transport_lci(self,
                             year: int | None = None,
                             eia_year: int | None = None,
                             ) -> pd.DataFrame:
        """Compute plant-level coal transport emission flows (kg) for coal
        model year 2020 or 2023."""
        model_year = int(
            year if year is not None else self.config.coal_model_year
        )
        transport_qty = self.data.load_coal_transportation(
            model_year, eia_year).copy()
        transport_qty["plant_id"] = (
            transport_qty["plant_id"]
            .astype("string")
            .str.strip()
            .astype("string[pyarrow]")
        )
        transport_qty["quantity"] = pd.to_numeric(
            transport_qty["quantity"], errors="coerce").astype("float64")

        if model_year == 2023:
            self.logger.info("Building 2023 coal model transport LCI")
            factors = self.data.load_coal_transport_2023_lci().copy()
            merged = transport_qty.merge(
                factors, on="coal_source_code", how="left"
            )
            merged["FlowAmount"] = (
                pd.to_numeric(
                    merged["FlowAmount"], errors="coerce"
                ).fillna(0.0) * merged["quantity"]
            )
            # NOTE: the 'avoid double counting' note below was flagged by AI
            # because technically, you shouldn't be summing the quantity field
            # (it's the same for a given plant), but the note in
            # coal_upstream.py states that there is a chance that a plant has
            # the same flow from several basins---should this trigger a sum of
            # quantity? There are no instances of this in 2020 or 2023 datasets.
            transport_coal = (
                merged.groupby(
                    [
                        "plant_id",
                        "coal_source_code",
                        "Compartment",
                        "Name",
                        "FlowUUID",
                        "Unit",
                    ],
                    as_index=False,
                    dropna=False,
                )
                .agg(
                    quantity=("quantity", "first"),    # avoid double counting
                    FlowAmount=("FlowAmount", "sum"),
                )
                .rename(columns={"Name": "FlowName"})
            )
        elif model_year == 2020:
            self.logger.info("Building 2020 coal model transport LCI")
            factors, flow_map = self.data.load_coal_transport_2020_lci()
            emission_cols = [
                c
                for c in factors.columns
                if c != "coal_source_code" and "Unnamed" not in str(c)
            ]
            factors_num = factors.copy()
            for col in emission_cols:
                factors_num[col] = pd.to_numeric(
                    factors_num[col], errors="coerce"
                ).astype("float64")

            merged = transport_qty.merge(
                factors_num[["coal_source_code", *emission_cols]],
                on="coal_source_code",
                how="left",
            )
            for col in emission_cols:
                merged[col] = merged[col].fillna(0.0) * merged["quantity"]

            grouped = merged.groupby(
                ["plant_id", "coal_source_code"], as_index=False, dropna=False
            )[["quantity", *emission_cols]].sum()

            melted = grouped.melt(
                id_vars=["plant_id", "coal_source_code", "quantity"],
                value_vars=emission_cols,
                var_name="raw_flow_name",
                value_name="FlowAmount",
            )
            melted["raw_compartment"] = "emission/air"

            transport_coal = (
                melted.merge(
                    flow_map,
                    left_on=["raw_flow_name", "raw_compartment"],
                    right_on=["flowname", "compartment"],
                    how="left",
                )
                .drop(
                    columns=[
                        "raw_flow_name",
                        "raw_compartment",
                        "flowname",
                        "compartment",
                    ],
                    errors="ignore",
                )
                .rename(
                    columns={
                        "TargetFlowUUID": "FlowUUID",
                        "TargetFlowContext": "Compartment",
                        "TargetUnit": "Unit",
                        "TargetFlowName": "FlowName",
                    }
                )
            )
        else:
            raise ValueError(f"Unsupported coal model year: {model_year}")

        return self._attach_transport_metadata_and_dqi(
            transport_coal, target_year=model_year
        )

    def build_upstream_process_dicts(self, merged: pd.DataFrame) -> dict:
        """Build openLCA process dictionaries for US-average and regional upstream flows."""
        coal_type_inv = {v: k for k, v in COAL_TYPE_CODES.items()}
        mine_type_inv = {v: k for k, v in COAL_MINE_CODES.items()}
        basin_inv = {v: k for k, v in COAL_BASIN_CODES.items()}

        us_summary, regional_summary, plant_dict = self._summarize_upstream_flows(merged)
        process_dict: dict = {}

        dqi_lookup = (
            merged[
                [
                    "stage_code",
                    "FlowUUID",
                    *[c for c in self.DQI_COLS if c in merged.columns],
                ]
            ]
            .drop_duplicates(subset=["stage_code", "FlowUUID"])
        )

        for stage_code in us_summary["stage_code"].unique():
            self.logger.info(f"Building dictionary for {stage_code}")
            filtered = us_summary[
                (us_summary["stage_code"] == stage_code)
                & (us_summary["FlowName"] != "[no match]")
            ].dropna(subset=["FlowName"]).drop_duplicates(
                subset=["FlowName", "Compartment", "FlowAmount"]
            )
            if filtered.empty:
                continue

            stage_dqi = dqi_lookup[dqi_lookup["stage_code"] == stage_code].drop(
                columns=["stage_code"]
            )
            enriched = filtered.merge(stage_dqi, on="FlowUUID", how="left")
            exchanges = enriched.apply(
                self._exchange_table_creation_output, axis=1
            ).tolist()

            fuel_type = str(enriched["FuelCategory"].iloc[0])
            proc_name, ref_exchange, proc_type = (
                self._format_upstream_process_name_and_ref(
                    fuel_type=fuel_type,
                    stage_code=str(stage_code),
                    basin_inv=basin_inv,
                    coal_type_inv=coal_type_inv,
                    mine_type_inv=mine_type_inv,
                )
            )
            exchanges.append(ref_exchange)
            process_dict[stage_code] = self._process_table_creation_gen(
                proc_name, exchanges, proc_type
            )

        if not regional_summary.empty:
            ba_cols = [
                "FlowUUID",
                *[c for c in self.DQI_COLS if c in merged.columns],
                "plant_id",
                "stage_code",
            ]
            small_merged = merged[ba_cols].copy()
            small_merged["Balancing Authority Name"] = small_merged[
                "plant_id"
            ].map(plant_dict)
            small_merged["scen_name"] = (
                small_merged["stage_code"]
                + " - "
                + small_merged["Balancing Authority Name"]
            )
            small_merged = small_merged.drop_duplicates(
                subset=["scen_name", "FlowUUID"]
            )

            for scen_name in regional_summary["scen_name"].dropna().unique():
                logging.info(f"Building dictionary for {scen_name}")
                filtered = regional_summary[
                    (regional_summary["scen_name"] == scen_name)
                    & (regional_summary["FlowName"] != "[no match]")
                ].dropna(subset=["FlowName"]).drop_duplicates(
                    subset=["FlowName", "Compartment", "FlowAmount"]
                )
                if filtered.empty:
                    continue

                scen_dqi = small_merged[
                    small_merged["scen_name"] == scen_name
                ].drop(columns=["scen_name"])
                enriched = filtered.merge(
                    scen_dqi, on="FlowUUID", how="left", suffixes=("", "_right")
                )
                exchanges = enriched.apply(
                    self._exchange_table_creation_output, axis=1
                ).tolist()

                fuel_type = str(enriched["FuelCategory"].iloc[0])
                if "CONSTRUCTION" in fuel_type:
                    proc_name = f"power plant construction - {scen_name}"
                    exchanges.append(self._exchange_table_creation_ref(fuel_type))
                    process_dict[scen_name] = self._process_table_creation_gen(
                        proc_name, exchanges, fuel_type
                    )

        return process_dict

    def clean_json(self,
                   file_path: Path | str | None = None,
                   ) -> Path:
        """Clean an openLCA JSON-LD zip archive in place via atomic replacement.

        - Deduplicates zip entries
        - Removes zero-amount quantitative reference exchanges
        - Normalizes 'Heat input' elementary flow metadata
        - Applies ILCD process naming when enabled
        - Prunes unreferenced ``flows/*.json`` files

        Parameters
        ----------
        file_path : str, None, optional
            The JSON-LD file path. If not given, the Config class's ``namestr``
            is used.

        Returns
        -------
        Path
            The JSON-LD file path that was cleaned.
        """
        target_zip = self._resolve_jsonld_output_path(file_path)
        if not target_zip.exists():
            raise FileNotFoundError(f"JSON-LD archive not found: {target_zip}")

        clean_json(target_zip, self.config.use_ilcd)
        return target_zip

    def generate_upstream_coal(self,
                               year: int | None = None,
                               eia_year: int | None = None,
                               coal_model_year: int | None = None,
                               ) -> pd.DataFrame:
        """Generate annual coal mining and transportation FEDEFL-mapped emissions by plant and flow."""
        # Target year becomes the dataset year (should be EIA gen year).
        target_year = int(
            year if year is not None else self.config.eia_gen_year)
        gen_year = int(eia_year if eia_year is not None else target_year)
        model_year = int(
            coal_model_year if coal_model_year is not None else self.config.coal_model_year
        )
        self.logger.info(
            f"Gathering coal upstream inventory for year, {target_year}, and "
            f"{gen_year} generation using the {model_year} coal model."
        )

        coal_input_eia = self.data.build_upstream_coal_map(year=gen_year)
        coal_mining_inventory = self.data.load_coal_mining_lci(year=model_year)

        mining_df = self._resolve_coal_mining_flows(
            coal_input_eia=coal_input_eia,
            coal_mining_inventory=coal_mining_inventory,
            target_year=target_year,
        )

        transport_df = self.build_coal_transport_lci(model_year, gen_year)
        transport_df = self._gap_fill_missing_transport_plants(
            transport_df=transport_df,
            coal_input_eia=coal_input_eia,
        )

        self.logger.info("Combining coal mining and transport LCIs.")
        combined = pd.concat(
            [mining_df, transport_df], ignore_index=True, sort=False)
        combined["FuelCategory"] = pd.Series(
            ["COAL"] * len(combined), index=combined.index, dtype="string[pyarrow]"
        )
        combined = combined.rename(
            columns={
                "coal_source_code": "stage_code",
                "Source": "stage",
            }
        )
        combined["quantity"] = pd.to_numeric(
            combined["quantity"], errors="coerce")
        combined = combined[combined["quantity"] != 0].dropna(
            subset=["FlowName"])

        combined["Year"] = int(target_year)
        combined["Source"] = pd.Series(
            ["netlcoaleiafuel"] * len(combined),
            index=combined.index,
            dtype="string[pyarrow]",
        )

        sort_cols = [
            c
            for c in ("plant_id", "stage", "stage_code", "Compartment", "FlowName")
            if c in combined.columns
        ]
        if sort_cols:
            combined = combined.sort_values(sort_cols, kind="mergesort")

        self.logger.info("Returning sorted inventory.")
        return combined.reset_index(drop=True)

    def write_process_dicts_to_jsonld(self,
                                      *process_dicts: dict[str, Any],
                                      output_path: Path | str | None = None,
                                      to_save: bool = True,
                                      ) -> dict[str, Any]:
        """Merge process dictionaries, finalize openLCA UUIDs, and optionally write JSON-LD."""
        merged_processes: dict[str, Any] = {}
        for proc_map in process_dicts:
            if not proc_map:
                continue
            merged_processes.update(proc_map)

        target_path = self._resolve_jsonld_output_path(output_path)
        if to_save:
            target_path.parent.mkdir(parents=True, exist_ok=True)

        updated_dicts = write_olca_jsonld(
            merged_processes,
            str(target_path),
            to_save=to_save,
        )

        if to_save:
            self.logger.info("Wrote JSON-LD to %s", target_path)
        else:
            self.logger.info(
                "Finalized %d openLCA process dictionaries without saving to %s",
                len(updated_dicts),
                target_path,
            )

        return updated_dicts

##############################################################################
# MAIN
##############################################################################
if __name__ == '__main__':
    from electricitylci.model import ModelManager

    mc = ModelManager('tyler')
    root_logger = mc.config.get_logger()
    coal_df = mc.generate_upstream_coal()
    coal_dict = mc.build_upstream_process_dicts(coal_df)
    coal_dict = mc.write_process_dicts_to_jsonld(coal_dict, to_save=True)
    mc.clean_json()