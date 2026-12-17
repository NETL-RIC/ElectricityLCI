#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# data.py
#
##############################################################################
# DOCUMENTATION
##############################################################################
__doc__ = """

Changelog
---------
TODO:
-   create a configuration parameter to clear cached data on exit.

2026-12-16
-   Create a FEDEFL mapper object. Run comparison with v3 for coal mining.
    The new implementation picks up 22 new rows for previously unmapped,
    '1,2,3-Trimethylbenzene` emission to air.
-   Implemented adding BA info to data frame with plant IDs.
-   Add eLCI metadata handler.
-   Make mapping_to_fedelemflows an offline parquet dataset.

2026-12-15
-   FIX: bug in unit conversion for coal model 2023 transport LCI
    (coal quantity should be converted from short tons to kg).
-   Implement coal transportation LCI.

2026-12-14
-   Incorporate `load_coal_mining_lci`, replacing `read_coal_mining`;
    added support methods in elementaryflows.py; validated against version 3.

2026-12-10
-   Finish review of `_assign_netl_basins_and_codes`
-   Finish `_apportion_page1_consumption`
-   Test DataManager.build_upstream_coal_map against v3's
    `generate_upstream_coal_map`; all facilities found in both;
    some basin changes (about 12 of 350); some quantity changes (10%);
    mostly matched; happy with superior methods in DataManager.

2026-12-09
- Find U.S. County FIPS public data source
  https://www2.census.gov/geo/docs/reference/codes2020/national_county2020.txt (2020, text file, pipe delineated, 7 fields w/ header)
  https://www2.census.gov/geo/docs/reference/codes/files/national_county.txt (2010; text file, comma separated, 5 fields w/o header)
- Work on new, `build_upstream_coal_map`, and supporting methods.

2026-12-08:
- Start `build_cache` method, which reads config and gathers data.
- Incorporate and upgrade `find_file_in_folder` method.
- Create separate `_clean_df_column_names` static method.
- Two new properties to read local CSV datasets.
- Read methods for EIA 7A (no parquet)
- Load methods for EIA 923 schedules.

2026-11-24:
- Convert `read_bulk_zip` to handle one dataset at-a-time (if requested).
- Add date filter to `_rows_to_tidy` for EIA930 bulk operator data.
- Create `ba_codes` and `ferc_list` class properties.
- Refactor `_rows_to_tidy` -> `rows_to_tidy` to parse to and from regions for
  interchange data.
- Replace ba_cols with EIA region code API fetch.
- Upgrade `read_bulk_api` (in bulk_eia_data.py) and test
- TODO: consider 'keep_hawaii' configuration parameter.
- TODO: move on to next data API (e.g., EIA923, AMPT or CEMS)
- TODO: create an 'init' method that creates a logger and accesses all required
  datasets (based on config setting)

2026-11-19:
- Begin EIA930 bulk data management (`load_eia930_dataset`)
- Moved methods from eia_io_trading.py to bulk_eia_data.py for reuse.

2026-11-18:
- Upgrade xlrd Excel engine to python-calamine.
- Implement parquet file staging for EIA860
- Create method to wipe out staged parquets.

2026-11-17:
- Use 'ebm' virtual environment (Python 3.14)
- Created DataManager class with three pillars:
    1. Flexible-Year Data Readers (raw from data store)
    2. API Downloader Methods (from internet to data store)
    3. Pre-Processing & Harmonization (from raw to parquet)
- Handles for CER-REC, EIA930 (ba_codes), and Energy Futures (Canadian elect.)

2026-11-10:
- Create milestone 4.0 on GitHub (close milestone 2.1)
- Begin SI assistant for refactoring.
- Pick up with CONFIG and DATA manager designs.

Methods managed
---------------
- EIA-7A
- EIA860
- EIA923
- EIA930

"""


##############################################################################
# REQUIRED MODULES
##############################################################################
import importlib.util
from importlib.resources import files, as_file
import logging
from pathlib import Path
import re
from typing import Optional, Union, Callable, Any
import yaml

from appdirs import user_data_dir
import numpy as np
import pandas as pd
import requests
from pyarrow import ArrowTypeError

from electricitylci.bulk_eia_data import read_bulk_api
from electricitylci.bulk_eia_data import read_bulk_zip
from electricitylci.config import Config
from electricitylci.fedefl import FedeflMapper
from electricitylci.globals import COAL_MODEL_YEARS
from electricitylci.globals import COAL_TRANSPORT_DICT
from electricitylci.globals import COAL_TRANSPORT_MODES
from electricitylci.globals import COAL_TRANSPORT_WORKSHEETS
from electricitylci.globals import COAL_TYPE_CODES
from electricitylci.globals import COAL_BASIN_CODES
from electricitylci.globals import DEFAULT_2023_TRANSPORT_XLSX
from electricitylci.globals import EDX_2023_TRANSPORT_PACKAGE
from electricitylci.globals import EDX_2023_TRANSPORT_RESOURCE
from electricitylci.globals import EIA860_BASE_URL
from electricitylci.globals import EIA923_BASE_URL
from electricitylci.globals import MISSING_TOKENS
from electricitylci.globals import MONTHS
from electricitylci.globals import STATE_ABBREV
from electricitylci.utils import convert_factor
from electricitylci.utils import download
from electricitylci.utils import download_edx
from electricitylci.utils import download_unzip
from electricitylci.utils import read_spreadsheet_ml


##############################################################################
# CLASS DEFINITIONS
##############################################################################
class DataManager:
    """Upstream and local data management class supporting multi-year vintage
    lookups, API downloading, and eLCI data pre-processing harmonization.

    Examples
    --------
    >>> config = Config.from_yaml("ELCI_2023")
    >>> data = DataManager(config)
    """
    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Variables
    # ////////////////////////////////////////////////////////////////////////
    BOILER_FUEL_MONTHLY_PREFIXES: tuple[str, ...] = (
        "quantity_of_fuel_consumed",
        "mmbtu_per_unit",
        "sulfur_content",
        "ash_content",
    )
    '''tuple : EIA 923 boiler fuel worksheet monthly data prefixes.'''

    COUNTY_FIPS_URLS: dict[int, tuple[str, str, int | None]] = {
        2020: (
            "https://www2.census.gov/geo/docs/reference/codes2020/national_county2020.txt",
            "|",
            0,
        ),
        2010: (
            "https://www2.census.gov/geo/docs/reference/codes/files/national_county.txt",
            ",",
            None,
        ),
    }
    '''dict : Two census years' of county FIPS data.'''

    COUNTY_SUFFIX_RE = re.compile(
        r"\s+(?:County|Borough|Parish|Municipality|Census Area|City and Borough)$",
        flags=re.IGNORECASE,
    )
    '''re.compile : County name suffixes (e.g., to remove).'''

    EIA_BULK_ZIP = 'EBA.zip'
    '''str : The EBA.zip filename for EIA930 bulk operator data.'''

    EIA860_BA_COLS = [
        "Plant Id",
        "State",
        "NERC Region",
        "Balancing Authority Name",
        "Balancing Authority Code",
    ]
    '''list : Balancing authority column names for EIA 860 load plant sheet.'''

    GEN_FUEL_MONTHLY_PREFIXES: tuple[str, ...] = (
        "quantity",
        "elec_quantity",
        "mmbtuper_unit",
        "tot_mmbtu",
        "elec_mmbtu",
        "netgen",
    )
    '''tuple : EIA 923 generation and fuel worksheet numeric column header prefixes.'''

    PAREN_REGION_RE = re.compile(r"\s*\([^)]*\)\s*$")
    '''re.compile : Find parenthetical text in a string.'''

    SCHED8_AEC_STRING_COLS: tuple[str, ...] = (
        "plant_id",
        "name_of_environmental_equipment_or_technology_type",
        "pm_control_id",
        "so2_control_id",
        "nox_control_id",
        "mercury_control",
        "status",
        "pm_test_date",
        "so2_test_date",
        "year",
    )
    '''tuple : Formatted column headers for string-formatted Schedule 8c AEC.'''

    SCHED8_AEC_NUMERIC_COLS: tuple[str, ...] = (
        "hours_in_service",
        "nox_emission_rate_entire_year_lbs_mmbtu",
        "nox_emission_rate_may_through_september_lbs_mmbtu",
        "pm_emissions_rate_lbs_mmbtu",
        "pm_removal_efficiency_rate_at_annual_operating_factor",
        "pm_tested_efficiency_removal_at_100_load",
        "so2_removal_efficiency_rate_at_annual_operating_factor",
        "so2_tested_efficiency_removal_at_100_load",
        "fgd_sorbent_quantity_thousand_tons",
        "fgd_electricity_consumption_megawatthours",
        "mercury_removal_efficiency",
        "mercury_emission_rate",
        "acid_gas_removal_efficiency",
    )
    '''tuple : Formatted column headers for number-formatted Schedule 8c AEC.'''

    SUPPORTED_EIA860_DATASETS: tuple[str, ...] = (
            "plant",                        # Used
            "generator_operable",           # Used
            "generator_proposed",
            "generator_retired",
            "enviro_assoc_boiler_gen",
            "enviro_assoc_cooling",
            "enviro_assoc_stack",
            "enviro_assoc_particulate",
            "enviro_assoc_so2",             # Used
            "enviro_assoc_nox",             # Used
            "enviro_assoc_mercury",
            "enviro_equip_boiler_design",   # Used
            "enviro_equip_standards",
            "enviro_equip_cooling",
            "enviro_equip_particulate",
            "enviro_equip_fgd",
            "enviro_equip_stack",
        )
    '''tuple : all valid dataset keys supported by load_eia860_sheet'''

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Initialization
    # ////////////////////////////////////////////////////////////////////////
    def __init__(self, config_input: Union[str, Config]):
        if isinstance(config_input, Config):
            self.config = config_input
        elif isinstance(config_input, str):
            self.config = Config.from_yaml(config_input)
        else:
            raise TypeError(
                "DataManager requires a valid model name string or Config "
                "instance."
            )

        self.logger = logging.getLogger(__name__)
        self.data_root = Path(user_data_dir("electricitylci"))
        self.parent_data_root = self.data_root.parent

        # Prepare a staging folder for pre-processed parquet files.
        self.staged_dir = self.data_root / "staged"
        self.staged_dir.mkdir(parents=True, exist_ok=True)

        # Create FEDEFL mapper
        self.fedefl = FedeflMapper(
            staged_dir=self.staged_dir,
            safe_convert=self._safe_convert_to_pyarrow
        )

        # Static API URLs
        # TODO: Should these static URLs be class variables (rather than instance variables)?
        self.cer_rec_url: str = (
            "https://www.cer-rec.gc.ca/en"
            "/data-analysis/energy-commodities/electricity/statistics"
            "/electricity-trade-summary"
            "/electricity-trade-summary-resume-echanges-commerciaux"
            "-electricite.xlsx"
        )
        self.eia930_url: str = (
            "https://www.eia.gov/electricity/930-content"
            "/EIA930_Reference_Tables.xlsx"
        )

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Properties
    # ////////////////////////////////////////////////////////////////////////
    @property
    def ba_codes(self) -> list[str]:
        """Return a list of balancing authority short codes (EIA930 ref).
        Notably, drops Hawaii (HI), Canada, and Mexico BA codes."""
        ba_df = self.preprocess_eia930_ref_data()

        # HOTFIX: drop Hawaii (HECO) [26.03.19; TWD]
        # NOTE: Hawaii does not trade with other BA regions and the generation
        # processes for this BA are currently dropped.
        # TODO: consider making this a configuration setting (e.g., keep_hi).
        ba_df = ba_df.drop("HECO")

        # HOTFIX: remove Canada and Mexico from U.S. BA list [26.03.19; TWD]
        ca_filt = ba_df['EIA_Region'] != 'Canada'
        mx_filt = ba_df['EIA_Region'] != 'Mexico'
        us_ba_acronyms = sorted(list(
            ba_df.loc[(ca_filt & mx_filt), :].index.values
        ))

        return us_ba_acronyms

    @property
    def coal_basins_to_state(self) -> pd.DataFrame:
        """Return data frame of U.S. state abbreviations, each associate with
        up to two EIA coal basins (basin1 and basin2)."""
        file_name = "coal_state_to_basin.csv"
        data_path = self.get_packaged_data_path(file_name)
        try:
            df = self._read_csv_to_pd(data_path)
        except (OSError, FileNotFoundError) as e:
            self.logger.error("%s" % str(e))
            raise
        else:
            # Data typing and cleaning.
            df["state"] = df["state"].astype("string").str.strip().str.upper()
            return df

    @property
    def eia_to_netl_basins(self) -> pd.DataFrame:
        """Return data frame of EIA-to-NETL basin name pairings."""
        file_name = "eia_to_netl_basin.csv"
        data_path = self.get_packaged_data_path(file_name)
        try:
            df = self._read_csv_to_pd(data_path)
        except (OSError, FileNotFoundError) as e:
            self.logger.error("%s" % str(e))
            raise
        else:
            # Apply data typing and cleaning.
            df["eia_basin"] = df["eia_basin"].astype("string").str.strip()
            df["netl_basin"] = df["netl_basin"].astype("string").str.strip()
            return df

    @property
    def eia860_dataset_keys(self) -> list[str]:
        """Returns a sorted list of all valid EIA-860 dataset keys."""
        return sorted(list(self.SUPPORTED_EIA860_DATASETS))

    @property
    def energyfutures_url(self) -> str:
        """Dynamically resolves the Energy Futures data API URL based on the active config year."""
        return (
            "https://www.cer-rec.gc.ca/open/energy/energyfutures"
            f"{self.config.energyfutures_year}/"
            f"electricity-generation-{self.config.energyfutures_year}.csv"
        )

    @property
    def ferc_codes(self) -> list[str]:
        """Return list of FERC region abbreviations based on EIA930 ref table."""
        ba_df = self.preprocess_eia930_ref_data()
        ba_df = ba_df.drop("HECO")
        df_BA_NA = ba_df.reset_index()  # BAs of North America (BA_NA)
        ferc_list = df_BA_NA['FERC_Region_Abbr'].unique().tolist()
        return sorted(ferc_list)

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Static Methods
    # ////////////////////////////////////////////////////////////////////////
    @staticmethod
    def _build_county_region_lookup(eia7a_df: pd.DataFrame,
                                    fips_df: pd.DataFrame,
                                    ) -> pd.DataFrame:
        """Map (state_abbrev, county3) -> coal_supply_region using EIA-7A and Census FIPS."""
        # IN PROGRESS ----

        eia7a_sub = eia7a_df[
            ["mine_state", "mine_county", "coal_supply_region"]
        ].dropna(
            subset=["mine_state", "mine_county", "coal_supply_region"]
        ).copy()

        # Strip parenthetical region/coal-type suffixes
        # (e.g., "Pennsylvania (Anthracite)" -> "Pennsylvania")
        clean_state = (
            eia7a_sub["mine_state"]
            .astype("string")
            .str.strip()
            .str.replace(DataManager.PAREN_REGION_RE, "", regex=True)
            .str.strip()
        )
        # Add state abbreviation
        eia7a_sub["state_abbrev"] = (
            clean_state.str.lower().map(STATE_ABBREV).str.upper().astype("string[pyarrow]")
        )
        # Make certain county names do not have legal terms (e.g., "Borough")
        eia7a_sub["county_norm"] = DataManager._canonical_county_key(eia7a_sub["mine_county"])
        eia7a_sub["coal_supply_region"] = eia7a_sub["coal_supply_region"].astype("string[pyarrow]")

        # Count mine occurrences per (state_abbrev, county_norm,
        # coal_supply_region) to pick modal region.
        ranked = (
            eia7a_sub.dropna(subset=["state_abbrev", "county_norm"])
            .groupby(["state_abbrev", "county_norm", "coal_supply_region"], as_index=False)
            .size()
            .sort_values(["state_abbrev", "county_norm", "size"], ascending=[True, True, False])
            .drop_duplicates(subset=["state_abbrev", "county_norm"], keep="first")
        )

        # Clean up county FIPS.
        fips_norm = fips_df[["state_abbrev", "county_fips", "county_name"]].copy()
        fips_norm["state_abbrev"] = fips_norm["state_abbrev"].astype("string").str.strip().str.upper()
        fips_norm["county_fips"] = fips_norm["county_fips"].astype("string").str.strip().str.zfill(5)
        fips_norm["county3"] = fips_norm["county_fips"].str.slice(2, 5)
        fips_norm["county_norm"] = DataManager._canonical_county_key(
            fips_norm["county_name"]
        )

        # Exact normalized county name join within state
        # HOTFIX: use _canonical_county_key to fix capitalization, spacing,
        # and punctuation challenges.
        exact = ranked.merge(
            fips_norm[["state_abbrev", "county3", "county_norm"]],
            on=["state_abbrev", "county_norm"],
            how="inner",
        )

        # Prefix fallback for unmatched (state_abbrev, county_norm) pairs in
        # EIA-7A
        matched_pairs = set(zip(exact["state_abbrev"], exact["county_norm"]))
        unmatched_ranked = ranked[
            ~ranked.apply(lambda r: (r["state_abbrev"], r["county_norm"]) in matched_pairs, axis=1)
        ]

        prefix_rows: list[dict[str, str]] = []
        if not unmatched_ranked.empty:
            fips_by_state = {
                st: grp for st, grp in fips_norm.dropna(subset=["county_norm"]).groupby("state_abbrev")
            }
            for row in unmatched_ranked.itertuples(index=False):
                state_fips_rows = fips_by_state.get(row.state_abbrev)
                if state_fips_rows is None or pd.isna(row.county_norm):
                    continue
                hits = state_fips_rows[
                    state_fips_rows["county_norm"].str.startswith(row.county_norm, na=False)
                ]
                for hit in hits.itertuples(index=False):
                    prefix_rows.append(
                        {
                            "state_abbrev": row.state_abbrev,
                            "county3": hit.county3,
                            "coal_supply_region": row.coal_supply_region,
                        }
                    )

        combined = pd.concat(
            [
                exact[["state_abbrev", "county3", "coal_supply_region"]],
                pd.DataFrame(prefix_rows, columns=["state_abbrev", "county3", "coal_supply_region"]),
            ],
            ignore_index=True,
        ).drop_duplicates(subset=["state_abbrev", "county3"], keep="first")

        combined["state_abbrev"] = combined["state_abbrev"].astype("string[pyarrow]")
        combined["county3"] = combined["county3"].astype("string").str.zfill(3).astype("string[pyarrow]")
        combined["coal_supply_region"] = combined["coal_supply_region"].astype("string[pyarrow]")
        return combined

    @staticmethod
    def _coerce_numeric_cols(df: pd.DataFrame, columns: list[str] | tuple[str, ...]) -> pd.DataFrame:
        """Clean missing markers (e.g. '.') and coerce columns to numeric before PyArrow cast."""
        for col in columns:
            if col in df.columns:
                cleaned = (
                    df[col]
                    .astype("string")
                    .str.strip()
                    .replace({token: pd.NA for token in MISSING_TOKENS})
                )
                df[col] = pd.to_numeric(cleaned, errors="coerce")
        return df

    @staticmethod
    def _is_missing(val: object) -> bool:
        """Return True for None, pd.NA, or float NaN scalars."""
        if val is None or val is pd.NA:
            return True
        if isinstance(val, float) and pd.isna(val):
            return True
        return False

    @staticmethod
    def _normalize_str_ids(df: pd.DataFrame,
                           columns: tuple[str, ...]) -> pd.DataFrame:
        """Normalize identifier columns to clean ``string[pyarrow]`` values."""
        for col in columns:
            if col in df.columns:
                cleaned = (
                    df[col]
                    .astype("string")
                    .str.strip()
                    .str.replace(r"\.0$", "", regex=True)
                    .replace({"": pd.NA, "nan": pd.NA, "None": pd.NA, "<NA>": pd.NA})
                )
                df[col] = cleaned.astype("string[pyarrow]")
        return df

    @staticmethod
    def _normalize_transport_codes(series: pd.Series) -> pd.Series:
        """Map legacy transport column names and aliases to canonical mode names."""
        cleaned = series.astype("string").str.strip()
        combined_map = {**COAL_TRANSPORT_DICT}
        return cleaned.replace(combined_map).astype("string[pyarrow]")

    @staticmethod
    def _process_coal_transport_2023_lci(df: pd.DataFrame,
                                         flow_map_df: pd.DataFrame,
                                         mode_name: str,
                                         ) -> pd.DataFrame:
        """Map the 2023 transport mode emission sheet onto canonical FEDEFL flows."""
        merged = flow_map_df.merge(
            df,
            left_on=["TargetFlowName", "TargetFlowContext", "TargetUnit"],
            right_on=["Name", "Compartment", "Unit"],
            how="left",
        )

        # Barge and Ocean Vessel can omit flows such as Mercury and Aldehydes,
        # CS; fall back to target flow metadata and 0.0 per kg*km when
        # unmatched.
        merged["Name"] = (
            merged["Name"]
            .fillna(merged["TargetFlowName"])
            .astype("string[pyarrow]")
        )
        merged["Compartment"] = (
            merged["Compartment"]
            .fillna(merged["TargetFlowContext"])
            .astype("string[pyarrow]")
        )
        merged["Unit"] = (
            merged["Unit"]
            .fillna(merged["TargetUnit"])
            .astype("string[pyarrow]")
        )

        amount_col = "Amount (per kg*km)"
        merged["FlowAmount"] = (
            pd.to_numeric(merged[amount_col], errors="coerce")
            .fillna(0.0)
            .astype("float64")
        )
        merged["FlowUUID"] = merged["TargetFlowUUID"].astype("string[pyarrow]")
        merged["coal_source_code"] = pd.Series(
            [str(mode_name)] * len(merged),
            index=merged.index,
            dtype="string[pyarrow]",
        )

        drop_cols = [
            "TargetFlowName",
            "TargetFlowContext",
            "TargetUnit",
            "TargetFlowUUID",
            "Category",
            amount_col,
        ]
        return merged.drop(columns=drop_cols, errors="ignore")

    @staticmethod
    def _read_csv_to_pd(file_path) -> pd.DataFrame:
        file_path = Path(file_path)
        err_str = "Failed to read, %s, from %s!" % (
            file_path.name, str(file_path.parent)
        )
        if file_path.is_file():
            try:
                df = pd.read_csv(file_path)
            except Exception as e:
                err_str += " %s" % str(e)
                raise OSError(err_str)
            else:
                return df
        else:
            raise FileNotFoundError(err_str)

    @staticmethod
    def _remove_table_note(df: pd.DataFrame) -> pd.DataFrame:
        """Remove trailing 'NOTE:' footer rows present in EIA-860 worksheets."""
        if df.empty:
            return df

        last_row_first_col = str(df.iloc[-1, 0])
        if last_row_first_col.strip().upper().startswith("NOTE:"):
            logging.info("Removing table footer from EIA-860 worksheet")
            return df.iloc[:-1].copy()
        return df

    @staticmethod
    def _resolve_excel_engine(preferred: str = "calamine") -> str:
        """Return a supported Excel engine name without triggering default warnings."""
        if preferred == "calamine" and importlib.util.find_spec("python_calamine") is not None:
            return "calamine"
        return "openpyxl"

    @staticmethod
    def _canonical_county_key(series: pd.Series) -> pd.Series:
        """Build a punctuation-, spacing-, and case-insensitive county match key."""
        saint_prefix_re = re.compile(r"\bst\.?\s+", flags=re.IGNORECASE)
        non_alnum_re = re.compile(r"[^a-z0-9]+")

        s = series.astype("string").str.strip().str.lower()
        s = s.str.replace(
            DataManager.COUNTY_SUFFIX_RE, "", regex=True).str.strip()
        s = s.str.replace(saint_prefix_re, "st ", regex=True)
        # Collapse spaces, periods, hyphens, and apostrophes
        # (e.g., "De Kalb" == "DeKalb", "St. Clair" == "St Clair",
        # "McLean" == "Mclean")
        s = s.str.replace(non_alnum_re, "", regex=True)
        return s.replace(
            {"": pd.NA, "nan": pd.NA, "<NA>": pd.NA}).astype("string[pyarrow]")

    @staticmethod
    def _clean_county_name(series: pd.Series) -> pd.Series:
        """Return normalized county/equivalent names with trailing legal suffixes removed."""
        cleaned = series.astype("string").str.strip()
        stripped = cleaned.str.replace(
            DataManager.COUNTY_SUFFIX_RE, "", regex=True).str.strip()
        return stripped.replace(
            {"": pd.NA, "nan": pd.NA, "<NA>": pd.NA}).astype("string[pyarrow]")

    @staticmethod
    def _clean_df_column_names(df: pd.DataFrame) -> pd.DataFrame:
        """Remove special characters and convert column names to snake case.
        Based on `_clean_columns` in coal_upstream.py.
        """
        df.columns = (
            df.columns.str.lower()
            .str.replace(r"[^0-9a-zA-Z\-]+", " ", regex=True)
            .str.replace("-", "", regex=False)
            .str.strip()
            .str.replace(" ", "_", regex=False)
        )
        return df


    @staticmethod
    def _clean_eia860_columns(df: pd.DataFrame, year: Optional[int] = None) -> pd.DataFrame:
        """Normalize EIA-860 column names to snake_case and harmonize legacy vintage headers."""
        # 1. Strip line breaks and align core keys with EIA-923 before
        #    snake_casing.
        df.columns = (
            df.columns.str.replace("\n", " ", regex=False)
            .str.replace("Plant Code", "Plant Id", regex=False)
            .str.replace("Plant State", "State", regex=False)
        )

        # 2. Convert to clean snake_case (same as _clean_df_column_names).
        df.columns = (
            df.columns.str.lower()
            .str.replace(r"[^0-9a-zA-Z\-]+", " ", regex=True)
            .str.replace("-", "", regex=False)
            .str.strip()
            .str.replace(" ", "_", regex=False)
        )

        # 3. Harmonize 2011–2012 firing type and plant ID column names
        if year is not None:
            column_mapping: dict[str, str] = {}
            # HOTFIX: 2011 'zip5' column.
            if 'zip5' in df.columns:
                column_mapping['zip5'] = 'zip'

            if year == 2011:
                column_mapping = {
                    "fire_primary_fuel1": "firing_type_1",
                    "fire_primary_fuel2": "firing_type_2",
                    "fire_primary_fuel3": "firing_type_3",
                    "plant_code": "plant_id",
                }
            elif year == 2012:
                column_mapping = {
                    "fire_primary_fuel_1": "firing_type_1",
                    "fire_primary_fuel_2": "firing_type_2",
                    "fire_primary_fuel_3": "firing_type_3",
                }
            if column_mapping:
                df = df.rename(columns=column_mapping)

        # 4. Enforce PyArrow string dtype on plant_id and mixed alphanumeric
        #    columns (note that this is an incomplete list of string fixes;
        #    moved to :func:`_safe_convert_to_pyarrow` to handle the rest).
        string_id_cols = (
            "generator_id",
            "boiler_id",
            "boiler_status",
            "city",
            "cooling_id",
            "ferc_cogeneration_docket_number",
            "mercury_control_id",
            "new_source_review_permit",
            "nox_control_id",
            "plant_id",
            "particulate_collector_id",
            "ferc_exempt_wholesale_generator_docket_number",
            "ferc_small_power_producer_docket_number",
            "so2_control_id",
            "stack_flue_id",
            "street_address",
            "zip",
        )
        for col in string_id_cols:
            if col in df.columns:
                df[col] = df[col].astype("string[pyarrow]")

        return df

    @staticmethod
    def _parse_timestamp(raw_dates: list) -> pd.DatetimeIndex:
        """Shared robust timestamp parser for EIA-930 raw data points."""
        try:
            return pd.to_datetime(raw_dates, utc=True, format='%Y%m%dT%HZ')
        except ValueError:
            try:
                return pd.to_datetime([d + ":00" for d in raw_dates], format='%Y%m%dT%H%z')
            except ValueError:
                return pd.to_datetime(raw_dates)

    @staticmethod
    def _safe_convert_to_pyarrow(df: pd.DataFrame, max_retries: int = 10) -> pd.DataFrame:
        """
        Iteratively convert a DataFrame to pyarrow backend dtypes, catching
        mixed-type object column failures one by one and forcing them to string
        until the entire DataFrame converts cleanly.
        """
        for _ in range(max_retries):
            try:
                df.convert_dtypes(dtype_backend="pyarrow")
            except ArrowTypeError as e:
                err_msg = str(e)
                patched = False

                # Scan object columns to find which one triggered the error
                for col in df.select_dtypes(include=["object"]).columns:
                    if col in err_msg or f"column {col}" in err_msg:
                        df[col] = df[col].astype(str).replace({"nan": None, "None": None, "<NA>": None})
                        df[col] = df[col].astype("string[pyarrow]")
                        patched = True
                        break # Break inner loop to retry conversion with this fix applied

                # Fallback if error message didn't cleanly name the column
                if not patched:
                    for col in df.select_dtypes(include=["object"]).columns:
                        df[col] = df[col].astype(str).replace({"nan": None, "None": None, "<NA>": None})
                        df[col] = df[col].astype("string[pyarrow]")
                    break

        # Final blanket sweep: catch any straggler object columns that didn't
        # throw an error during conversion but would still crash .to_parquet()
        for col in df.select_dtypes(include=["object"]).columns:
            df[col] = df[col].astype(str).replace({"nan": None, "None": None, "<NA>": None})
            df[col] = df[col].astype("string[pyarrow]")

        return df.convert_dtypes(dtype_backend="pyarrow")

    @staticmethod
    def _safe_divide(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
        """Divide two float64 series safely, returning 0.0 where denominator is 0 or NA."""
        num = numerator.astype("float64")
        den = denominator.astype("float64")
        valid = den.notna() & (den != 0.0)
        out = pd.Series(0.0, index=num.index, dtype="float64")
        out.loc[valid] = num.loc[valid] / den.loc[valid]
        return out

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Private Class Methods
    # ////////////////////////////////////////////////////////////////////////
    def _apportion_page1_consumption(self,
                                     coded: pd.DataFrame,
                                     gen_fuel: pd.DataFrame,
                                     ) -> pd.DataFrame:
        """Compute mass/energy fractions and apportion EIA-923 Page 1 coal & RC consumption."""
        # Set the data formats for this method.
        receipts_clean = coded.copy()
        receipts_clean["plant_id"] = (
            receipts_clean["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        )
        receipts_clean["coal_type"] = (
            receipts_clean["coal_type"].astype("string").str.strip().str.upper().astype("string[pyarrow]")
        )
        receipts_clean["coal_source_code"] = (
            receipts_clean["coal_source_code"]
            .astype("string")
            .str.strip()
            .str.upper()
            .astype("string[pyarrow]")
        )
        receipts_clean["quantity"] = receipts_clean["quantity"].astype("float64")
        receipts_clean["heat_input"] = receipts_clean["heat_input"].astype("float64")

        # 1. Aggregate receipts by (plant_id, coal_type, coal_source_code)
        grouped = receipts_clean.groupby(
            ["plant_id", "coal_type", "coal_source_code"],
            as_index=False,
            dropna=False,
        )[["quantity", "heat_input"]].sum()

        # Within (plant_id, coal_type) totals
        type_qty_total = grouped.groupby(
            ["plant_id", "coal_type"],
            dropna=False
        )["quantity"].transform("sum")

        type_heat_total = grouped.groupby(
            ["plant_id", "coal_type"], dropna=False
        )["heat_input"].transform("sum")

        # Across plant_id totals
        plant_qty_total = grouped.groupby(
            ["plant_id"], dropna=False
        )["quantity"].transform("sum")

        plant_heat_total = grouped.groupby(
            ["plant_id"], dropna=False
        )["heat_input"].transform("sum")

        grouped["mass_fraction"] = self._safe_divide(
            grouped["quantity"],
            type_qty_total
        )
        grouped["energy_fraction"] = self._safe_divide(
            grouped["heat_input"],
            type_heat_total
        )
        grouped["mass_fraction_total"] = self._safe_divide(
            grouped["quantity"],
            plant_qty_total
        )
        grouped["energy_fraction_total"] = self._safe_divide(
            grouped["heat_input"],
            plant_heat_total
        )

        # 2. Aggregate EIA-923 Page 1 generation & fuel consumption by
        #    (plant_id, coal_type)
        gf = gen_fuel[[
            "plant_id",
            "reported_fuel_type_code",
            "electric_fuel_consumption_quantity",
            "elec_fuel_consumption_mmbtu",
        ]].copy()

        gf["plant_id"] = gf["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        fuel_code_upper = gf["reported_fuel_type_code"].astype("string").str.strip().str.upper()
        gf["coal_type"] = fuel_code_upper.map(
            {k.upper(): v.upper() for k, v in COAL_TYPE_CODES.items()}
        ).astype("string[pyarrow]")

        gf["electric_fuel_consumption_quantity"] = gf["electric_fuel_consumption_quantity"].astype("float64")
        gf["elec_fuel_consumption_mmbtu"] = gf["elec_fuel_consumption_mmbtu"].astype("float64")

        # Remove non-coal fuel types.
        gf_coal = gf.dropna(subset=["coal_type"])
        page1_grouped = gf_coal.groupby(
            ["plant_id", "coal_type"],
            as_index=False,
            dropna=False
        )[[
            "electric_fuel_consumption_quantity",
            "elec_fuel_consumption_mmbtu"
        ]].sum()

        # Extract Refined Coal (RC) consumption per plant_id
        rc_rows = page1_grouped[page1_grouped["coal_type"] == "RC"].copy()
        rc_by_plant = (
            rc_rows.groupby(
                "plant_id",
                as_index=False,
                dropna=False
            )[[
                "electric_fuel_consumption_quantity",
                "elec_fuel_consumption_mmbtu"
            ]].sum().rename(
                columns={
                    "electric_fuel_consumption_quantity": "rc_coal_quantity",
                    "elec_fuel_consumption_mmbtu": "rc_coal_mmbtu",
                }
            )
        )

        # 3. Join Page 1 consumption and RC totals onto receipt source rows
        merged = grouped.merge(
            page1_grouped,
            on=["plant_id", "coal_type"],
            how="left",
        ).merge(
            rc_by_plant,
            on="plant_id",
            how="left",
        )

        # Apportion Page 1 fuel consumption by coal_type share
        has_p1_qty = merged["electric_fuel_consumption_quantity"].notna()
        has_p1_heat = merged["elec_fuel_consumption_mmbtu"].notna()

        new_quantity = pd.Series(0.0, index=merged.index, dtype="float64")
        new_heat_input = pd.Series(0.0, index=merged.index, dtype="float64")

        new_quantity.loc[has_p1_qty] = (
            merged.loc[has_p1_qty, "mass_fraction"]
            * merged.loc[has_p1_qty, "electric_fuel_consumption_quantity"]
        )
        new_heat_input.loc[has_p1_heat] = (
            merged.loc[has_p1_heat, "energy_fraction"]
            * merged.loc[has_p1_heat, "elec_fuel_consumption_mmbtu"]
        )

        # Add Refined Coal (RC) apportioned across the plant's total coal
        # receipts
        has_rc_qty = merged["rc_coal_quantity"].notna()
        has_rc_heat = merged["rc_coal_mmbtu"].notna()

        new_quantity.loc[has_rc_qty] += (
            merged.loc[has_rc_qty, "mass_fraction_total"] * merged.loc[has_rc_qty, "rc_coal_quantity"]
        )
        new_heat_input.loc[has_rc_heat] += (
            merged.loc[has_rc_heat, "energy_fraction_total"] * merged.loc[has_rc_heat, "rc_coal_mmbtu"]
        )

        result = pd.DataFrame(
            {
                "plant_id": merged["plant_id"],
                "coal_source_code": merged["coal_source_code"],
                "quantity": new_quantity,
                "heat_input": new_heat_input,
            }
        )
        return result

    def _assign_netl_basins_and_codes(self,
                                      df: pd.DataFrame,
                                      ) -> pd.DataFrame:
        """Assign NETL basins, coal types, heat input, and coal_source_code values."""
        # NOTE: `out` represents the matched supply regions for EIA 923 fuel
        # receipts based on EIA 7A reports (MSHA).
        out = df.copy()

        # Key piece of information: to map EIA to NETL basin names.
        eia_to_netl = self.eia_to_netl_basins.copy()
        eia_basin_to_netl = dict(
            zip(eia_to_netl["eia_basin"], eia_to_netl["netl_basin"])
        )

        # 1. Map matched EIA coal supply regions to NETL basins from MSHA/
        #    county FIPS matching
        eia_basin = out["eia_coal_supply_region"].astype("string").str.strip()

        # 2. State-level fallback for rows still missing an EIA basin.
        #    (e.g., IMP, C02, C03, <NA>)
        missing_eia_basin = eia_basin.isna()
        if missing_eia_basin.any():
            # Key piece of information: EIA basin(s) associated with each state.
            state_df = self.coal_basins_to_state.copy()
            state_key = state_df["state"].astype("string").str.strip().str.upper()
            b1_map = dict(
                zip(state_key, state_df["basin1"].astype("string").str.strip())
            )
            b2_map = dict(
                zip(state_key, state_df["basin2"].astype("string").str.strip())
            )

            # Create series of EIA basin names associate with each state.
            receipt_state = out["coalmine_state"].astype("string").str.strip().str.upper()
            # Note: there are not NaNs to fill as all rows have a basin1 entry.
            state_eia_basin = receipt_state.map(b1_map).fillna(receipt_state.map(b2_map))

            # For 2023, there are 30 rows unmatched.
            # These are plants with no coalmine info from KY, ND, NM, OH, WV.

            # Update coal supply region based on state map.
            eia_basin = eia_basin.where(~missing_eia_basin, state_eia_basin)
            newly_state_matched = (
                missing_eia_basin
                & state_eia_basin.notna()
                & (out["region_match_source"] == "unmatched")
            )
            out.loc[newly_state_matched, "region_match_source"] = "state_basin"

        # Map resolved EIA basin name -> NETL basin name
        out["netl_basin"] = eia_basin.map(eia_basin_to_netl)

        # 3. Lignite overrides for Interior and Western regions
        energy_src = out["energy_source"].astype("string").str.strip().str.upper()
        eia_basin_clean = eia_basin.astype("string").str.strip()

        out.loc[
            (energy_src == "LIG") & (eia_basin_clean == "Interior"),
            "netl_basin"
        ] = "Gulf Lignite"

        out.loc[
            (energy_src == "LIG") & (eia_basin_clean == "Western"),
            "netl_basin"
        ] = "Lignite"


        # 4. Map coal_type and compute heat_input (MMBtu)
        netl_basin_clean = out["netl_basin"].astype("string").str.strip()
        out["coal_basin_code"] = netl_basin_clean.map(COAL_BASIN_CODES).astype("string[pyarrow]")
        out["coal_type"] = energy_src.map(COAL_TYPE_CODES).astype("string[pyarrow]")
        out["heat_input"] = (
            out["quantity"].astype("float64")
            * out["average_heat_content"].astype("float64")
        )

        # 5. Drop rows missing required code components and build vectorized
        #    coal_source_code.
        #    NOTE: in 2023, 'coalmine_type' was the limiting factor.
        required_cols = ["netl_basin", "coal_type", "coalmine_type"]
        before_drop = len(out)
        out = out.dropna(subset=required_cols).copy()
        dropped = before_drop - len(out)
        if dropped > 0:
            self.logger.info(
                f"Dropped {dropped} coal receipt rows missing {required_cols} before coding."
            )

        basin_code = out["coal_basin_code"].astype("string").str.strip()
        type_code = out["coal_type"].astype("string").str.strip()
        mtype_code = out["coalmine_type"].astype("string").str.strip()

        # NOTE: defines the coal source code (basin + coal type + mine type)
        out["coal_source_code"] = (
            basin_code + "-" + type_code + "-" + mtype_code
        ).str.upper().astype("string[pyarrow]")
        out["netl_basin"] = out["netl_basin"].astype("string").str.strip().astype("string[pyarrow]")
        out["coal_basin_code"] = basin_code.str.upper().astype("string[pyarrow]")
        out["coal_type"] = type_code.str.upper().astype("string[pyarrow]")

        return out

    def _make_2023_coal_transport_data(self, year: int) -> pd.DataFrame:
        """Build 2023 coal transport distances (kg * km) by plant, basin, and NERC region.

        Reads EIA 923 generation and EIA-7A coal quantities and heat input,
        maps plants to NERC region using EIA 860, combines with coal transport
        distances by mode based on NETL's 2023 coal model, and gap-fills
        missing modes using the U.S. average.

        Parameters
        ----------
        year : int
            The data year for EIA fuel receipts + generation and EIA-7A public
            coal.
        """
        target_year = int(year)

        # 1. Upstream coal map provides plant_id, coal_source_code, and
        #    quantity (short tons).
        coal_map_df = self.build_upstream_coal_map(year=target_year).copy()
        coal_map_df["plant_id"] = (
            coal_map_df["plant_id"].astype("string").str.strip().astype("string[pyarrow]")
        )
        # Extract basin type from coal source code (basin + coal type + mine)
        coal_map_df["Basin"] = (
            coal_map_df["coal_source_code"]
            .astype("string")
            .str.split("-", n=1)
            .str[0]
            .str.strip()
            .str.upper()
            .astype("string[pyarrow]")
        )
        coal_map_df["quantity"] = pd.to_numeric(
            coal_map_df["quantity"], errors="coerce").astype("float64")
        coal_map_df = coal_map_df.drop(
            columns=["coal_source_code", "heat_input"], errors="ignore")

        # 2. Map plant_id -> NERC Region from EIA-860
        ba_cols = [
            'plant_id', 'state','nerc_region',
            'balancing_authority_code','balancing_authority_name'
        ]
        ba_region_df = self.load_eia860_sheet(
            "plant", target_year, columns=ba_cols).copy()
        plant_col = "Plant Id" if "Plant Id" in ba_region_df.columns else "plant_id"
        nerc_col = "NERC Region" if "NERC Region" in ba_region_df.columns else "nerc_region"

        region_map = (
            ba_region_df[[plant_col, nerc_col]]
            .dropna(subset=[plant_col])
            .assign(
                _plant_key=lambda d: d[plant_col].astype("string").str.strip(),
                _nerc_val=lambda d: d[nerc_col].astype("string").str.strip(),
            )
            .drop_duplicates(subset=["_plant_key"], keep="first")
        )
        region_lookup = dict(
            zip(region_map["_plant_key"], region_map["_nerc_val"]))

        # NOTE: for 2023, there are 17 unmatched facilities for NERC region.
        # One is 6288 in AK. Others are not in EIA860 (e.g., 8827, 8837, 8845).
        coal_map_df["NERC Region"] = (
            coal_map_df["plant_id"].astype("string").map(region_lookup).astype("string[pyarrow]")
        )

        # 3. Load NETL's 2023 coal transport distance table (miles)
        transport_path = self.get_packaged_data_path(
            "coal/2023/coal_transport_dist.csv"
        )
        if not transport_path.is_file():
            raise FileNotFoundError(
                f"Failed to find 2023 coal transportation data file, {transport_path!s}"
            )

        # Includes columns: 'Basin', 'NERC Region', 'Belt', 'Truck',
        # 'Barge', 'Ocean Vessel', and 'Train'.
        coal_trans_df = pd.read_csv(transport_path, low_memory=False)
        basin_code_map = {**COAL_BASIN_CODES, "West/North West": "WNW"}

        # Fix Train to Railroad.
        if "Train" in coal_trans_df.columns and "Railroad" not in coal_trans_df.columns:
            coal_trans_df = coal_trans_df.rename(columns={"Train": "Railroad"})

        raw_basin = coal_trans_df["Basin"].astype("string").str.strip()
        is_us_avg = raw_basin.str.lower() == "u.s. average"
        us_avg_rows = coal_trans_df.loc[is_us_avg].reset_index(drop=True)

        coal_trans_df = coal_trans_df.loc[~is_us_avg].copy()
        coal_trans_df["Basin"] = (
            coal_trans_df["Basin"]
            .astype("string")
            .str.strip()
            .map(basin_code_map)
            .astype("string[pyarrow]")
        )
        if "NERC Region" in coal_trans_df.columns:
            coal_trans_df["NERC Region"] = (
                coal_trans_df["NERC Region"].astype("string").str.strip().astype("string[pyarrow]")
            )

        mode_cols = [
            c for c in COAL_TRANSPORT_MODES if c in coal_trans_df.columns]
        for col in mode_cols:
            coal_trans_df[col] = pd.to_numeric(
                coal_trans_df[col], errors="coerce").astype("float64")

        coal_trans_df = coal_trans_df.dropna(
            subset=["Basin", "NERC Region"]).copy()

        # 4. Merge on (Basin, NERC Region) and fill missing mode distances
        #    from U.S. Average
        merged = coal_map_df.merge(
            coal_trans_df,
            on=["Basin", "NERC Region"],
            how="left",
        )

        for col in mode_cols:
            us_val = (
                float(pd.to_numeric(us_avg_rows.loc[0, col], errors="coerce"))
                if (not us_avg_rows.empty and col in us_avg_rows.columns)
                else 0.0
            )
            merged[col] = pd.to_numeric(merged[col], errors="coerce").fillna(us_val).astype("float64")

        # 5. Convert miles -> km and multiply by coal quantity in kg
        #    (short_tons * short_ton_to_kg)
        mi_to_km = convert_factor("mi", "km")
        short_ton_to_kg = convert_factor("short_ton", "kg")
        coal_kg = merged["quantity"].fillna(0.0).astype("float64") * short_ton_to_kg

        for col in mode_cols:
            merged[col] = merged[col] * mi_to_km * coal_kg

        return merged

    def _map_coal_mining_fedelemflows(self, df: pd.DataFrame) -> pd.DataFrame:
        """Normalize NETL flow names, map to FEDEFL, drop unmatched emissions, and sync UUIDs.

        Notes
        -----
        Replaces coal_upstream.py -> fix_coal_mining_lci
        """
        self.logger.info("Mapping coal mining flows to FEDEFL")
        base = self.fedefl.correct_netl_flow_names(df, amount_col="Results")

        orig_uuid = (
            base["FlowUUID"].astype("string")
            if "FlowUUID" in base.columns
            else pd.Series(pd.NA, index=base.index, dtype="string")
        )
        if "FlowUUID" in base.columns:
            base = base.rename(columns={"FlowUUID": "FlowUUID_orig"})

        mapped = self.fedefl.map_flows(
            base,
            scope="full",
            amount_col="Results",
            keep_source_list_name=True
        )
        flow_type = mapped["FlowType"].astype("string") if "FlowType" in mapped.columns else base["FlowType"].astype("string")
        mapped_uuid = mapped["FlowUUID"].astype("string") if "FlowUUID" in mapped.columns else pd.Series(pd.NA, index=base.index, dtype="string")

        if "input" in mapped.columns:
            is_input = mapped["input"].astype("boolean").fillna(False)
        elif "input" in base.columns:
            is_input = base["input"].astype("boolean").fillna(False)
        else:
            is_input = pd.Series(False, index=base.index, dtype="boolean")

        is_elem = flow_type == "ELEMENTARY_FLOW"
        is_unmapped_elem = is_elem & mapped_uuid.isna() & (~is_input)

        dropped_count = int(is_unmapped_elem.sum())
        if dropped_count > 0:
            self.logger.info(f"Dropping {dropped_count} unmatched non-input elementary flows")

        keep_mask = ~is_unmapped_elem
        out = base.loc[keep_mask].copy().reset_index(drop=True)
        mapped_kept = mapped.loc[keep_mask].copy().reset_index(drop=True)
        orig_uuid_kept = orig_uuid.loc[keep_mask].reset_index(drop=True)
        mapped_uuid_kept = mapped_uuid.loc[keep_mask].reset_index(drop=True)
        flow_type_kept = flow_type.loc[keep_mask].reset_index(drop=True)
        is_input_kept = is_input.loc[keep_mask].reset_index(drop=True)

        if "FlowUUID_orig" in out.columns:
            out = out.drop(columns=["FlowUUID_orig"])
        out["FlowUUID"] = orig_uuid_kept

        update_mask = (flow_type_kept == "ELEMENTARY_FLOW") & mapped_uuid_kept.notna() & (~is_input_kept)
        updated_count = int(update_mask.sum())
        if updated_count > 0:
            self.logger.info(
                f"Updating {updated_count} FlowUUIDs, Compartments, and Units from FEDEFL"
            )
            out.loc[update_mask, "FlowUUID"] = mapped_uuid_kept.loc[update_mask]
            if "Compartment" in mapped_kept.columns:
                out.loc[update_mask, "Compartment"] = mapped_kept.loc[update_mask, "Compartment"]
            if "Unit" in mapped_kept.columns:
                out.loc[update_mask, "Unit"] = mapped_kept.loc[update_mask, "Unit"]

        return out

    def _match_coal_supply_regions(self,
                                   receipts_df: pd.DataFrame,
                                   eia7a_df: pd.DataFrame,
                                   fips_df: pd.DataFrame,
                                   ) -> pd.DataFrame:
        """Match EIA-923 coal fuel receipts to EIA coal supply regions via MSHA and FIPS."""
        df = receipts_df.copy()

        # Pass 1: Match on coalmine_msha_id -> EIA-7A msha_id
        msha_lookup = (
            eia7a_df[["msha_id", "coal_supply_region"]]
            .dropna(subset=["msha_id", "coal_supply_region"])
            .assign(msha_id=lambda d: d["msha_id"].astype("string").str.strip())
            .loc[lambda d: d["msha_id"] != ""]
            .drop_duplicates(subset=["msha_id"], keep="first")
            .rename(columns={"coal_supply_region": "_msha_region"})
        )
        msha_lookup["msha_id"] = msha_lookup["msha_id"].astype("string[pyarrow]")
        msha_lookup["_msha_region"] = msha_lookup["_msha_region"].astype("string[pyarrow]")

        # Add public coal MSHA data to EIA 923 fuel receipts.
        df = df.merge(
            msha_lookup,
            how="left",
            left_on="coalmine_msha_id",
            right_on="msha_id",
        ).drop(columns=["msha_id"])
        df["eia_coal_supply_region"] = df["_msha_region"].astype("string[pyarrow]")

        # Note where msha matches were successful.
        df["region_match_source"] = pd.Series(
            ["msha" if pd.notna(v) else pd.NA for v in df["eia_coal_supply_region"]],
            index=df.index,
            dtype="string[pyarrow]",
        )

        # Pass 2: Match remaining rows via (coalmine_state, coalmine_county)
        # and Census FIPS
        unmatched_mask = df["eia_coal_supply_region"].isna()
        if unmatched_mask.any():
            # Find county3 FIPS for each State-County pair in EIA 7A.
            county_lookup = self._build_county_region_lookup(
                eia7a_df=eia7a_df, fips_df=fips_df).rename(
                columns={"coal_supply_region": "_fips_region"}
            )

            # Create utility fields for matching state key and county3 key.
            unmatched_sub = df.loc[unmatched_mask, ["coalmine_state", "coalmine_county"]].copy()
            unmatched_sub["_orig_idx"] = unmatched_sub.index
            unmatched_sub["_state_key"] = (
                unmatched_sub["coalmine_state"].astype("string").str.strip().str.upper()
            )
            raw_county = unmatched_sub["coalmine_county"].astype("string").str.strip()
            unmatched_sub["_county3_key"] = raw_county.where(
                raw_county.str.fullmatch(r"\d+").fillna(False),
                pd.NA,
            ).str.zfill(3)

            # Add `_fips_region` to unmatched rows.
            fips_matched = unmatched_sub.merge(
                county_lookup,
                how="left",
                left_on=["_state_key", "_county3_key"],
                right_on=["state_abbrev", "county3"],
            ).set_index("_orig_idx")

            # Add matches to EIA coal supply region and note their source.
            newly_matched = fips_matched["_fips_region"].notna()
            df.loc[
                newly_matched[newly_matched].index,
                "eia_coal_supply_region"
            ] = (
                fips_matched.loc[newly_matched, "_fips_region"].astype("string[pyarrow]")
            )
            df.loc[newly_matched[newly_matched].index, "region_match_source"] = "county_fips"

        df["region_match_source"] = df["region_match_source"].fillna(
            "unmatched").astype("string[pyarrow]")
        df = df.drop(columns=["_msha_region"], errors="ignore")

        counts = df["region_match_source"].value_counts(dropna=False).to_dict()
        self.logger.info(
            f"Coal supply region matching complete ({len(df)} receipt rows): {counts}"
        )
        return df

    def _postprocess_boiler_fuel(self, df: pd.DataFrame) -> pd.DataFrame:
        """Apply Page 3-specific identifier cleanup before PyArrow conversion."""
        df = self._normalize_str_ids(df, columns=("plant_id", "boiler_id"))
        monthly_numeric_cols = [
            f"{prefix}_{month}"
            for prefix in self.BOILER_FUEL_MONTHLY_PREFIXES
            for month in MONTHS
        ]
        return self._coerce_numeric_cols(df, monthly_numeric_cols)

    def _postprocess_fuel_receipts(self, df: pd.DataFrame) -> pd.DataFrame:
        """Apply Page 5-specific identifier cleanup before PyArrow conversion."""
        df = self._normalize_str_ids(
            df,
            columns=("plant_id", "coalmine_msha_id", "coalmine_county"),
        )
        if "coalmine_county" in df.columns:
            county = df["coalmine_county"].str.strip()
            # Pad purely numeric county codes (e.g., "1" or "01" -> "001") while
            # preserving non-numeric codes like "IMP", "C02", "C03", and <NA>.
            is_digits = county.str.fullmatch(r"\d+").fillna(False)
            padded = county.where(~is_digits, county.str.zfill(3))
            df["coalmine_county"] = padded.astype("string[pyarrow]")

        return df

    def _postprocess_generation_and_fuel(self, df: pd.DataFrame) -> pd.DataFrame:
        """Apply Page 1-specific identifier cleanup before PyArrow conversion."""
        df = self._normalize_str_ids(
            df,
            columns=("plant_id", "nuclear_unit_id", "operator_id"),
        )
        monthly_numeric_cols = [
            f"{prefix}_{month}"
            for prefix in self.GEN_FUEL_MONTHLY_PREFIXES
            for month in MONTHS
        ]
        return self._coerce_numeric_cols(df, monthly_numeric_cols)

    def _postprocess_sched8_aec(self, df: pd.DataFrame) -> pd.DataFrame:
        """Normalize Schedule 8 Page 8C fields before PyArrow conversion."""
        df = self._normalize_str_ids(df, columns=self.SCHED8_AEC_STRING_COLS)
        df = self._coerce_numeric_cols(df, self.SCHED8_AEC_NUMERIC_COLS)
        return df

    def _read_bulk_zip_to_tidy(self, dataset_type : str, target_year : int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Parse EBA.zip and convert raw JSON lines directly into a tidy
        data frame for a given target year."""
        zip_folder = self.get_eia930_dir()
        zip_path = zip_folder / self.EIA_BULK_ZIP
        df = read_bulk_zip(
            zip_path, self.config.bypass_bulk_vintage, dataset_type
        )

        return self.rows_to_tidy(df, dataset_type, target_year)

    def _read_bulk_api_dataset(self, dataset_type: str, yr: int) -> pd.DataFrame:
        """Queries the EIA API for a specific dataset, parses rows, and returns a tidy DataFrame."""
        rows = read_bulk_api(self.config.eia_api_key, yr, dataset_type)
        if dataset_type == 'net_gen':
            return self.rows_to_tidy(rows, 'net_gen', yr)
        elif dataset_type == 'demand':
            return self.rows_to_tidy(rows, 'demand', yr)
        elif dataset_type == 'interchange':
            return self.rows_to_tidy(rows, 'interchange', yr)
        else:
            raise ValueError(f"Unknown EIA-930 dataset type: {dataset_type}")

    def _resolve_process_metadata_path(self) -> Path:
        """Resolve ``process_metadata.yml`` from DataManager paths or package data."""
        pkg_candidate = self.get_packaged_data_path("process_metadata.yml")
        if pkg_candidate.is_file():
            return pkg_candidate

        raise FileNotFoundError(
            "Could not locate 'process_metadata.yml' in DataManager paths or package data."
        )

    def _save_staged_parquet(self, df: pd.DataFrame, filename: str) -> pd.DataFrame:
        """Helper to safely convert data to PyArrow and write Zstd-compressed Parquet."""
        parquet_path = Path(self.staged_dir) / filename

        # Ensure PyArrow compatible types before writing
        df = self._safe_convert_to_pyarrow(df)
        df.to_parquet(
            parquet_path, engine="pyarrow", compression="zstd", index=False
        )
        return df

    def _stage_eia923_table(self,
                            year: int,
                            cache_stem: str,
                            sheet_name: str | int,
                            skiprows: int,
                            file_pattern_match: list[str] | tuple[str, ...] = ("2_3_4_5", "xlsx"),
                            usecols: str | list[str] | None = None,
                            excel_dtypes: dict[str, type] | None = None,
                            postprocess: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
                            force_reprocess: bool = False,
                            ) -> pd.DataFrame:
        """A single private method for reading EIA 923 schedule data."""
        parquet_name = f"{cache_stem}_{year}.parquet"
        parquet_path = self.staged_dir / parquet_name

        if parquet_path.exists() and not force_reprocess:
            self.logger.info("Returning data from cached parquet")
            return pd.read_parquet(
                parquet_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        raw_folder = self.get_eia923_dir(year)
        if not raw_folder.is_dir():
            self.logger.info(
                f"Downloading EIA-923 files for {year} into {raw_folder}"
            )
            raw_folder.mkdir(parents=True, exist_ok=True)
            self.download_eia923_data(year)

        # Useful for finding both "2_3_4_5" and "Schedule_8" workbooks.
        eia923_path, _ = self.find_file_in_folder(
            folder_path=raw_folder,
            file_pattern_match=list(file_pattern_match),
            return_name=True,
        )
        if eia923_path is None:
            raise FileNotFoundError(
                f"Could not find EIA-923 workbook in {raw_folder}"
            )

        self.logger.info(
            f"Reading EIA-923 '{sheet_name}' from {Path(eia923_path).name}"
        )
        df = pd.read_excel(
            eia923_path,
            sheet_name=sheet_name,
            skiprows=skiprows,
            usecols=usecols,
            dtype=excel_dtypes,
            engine=self._resolve_excel_engine("calamine"),
        )
        df = self._clean_df_column_names(df)
        if postprocess is not None:
            df = postprocess(df)
        df = self._save_staged_parquet(df, parquet_name)
        self.logger.info(f"Staged EIA-923 data to {parquet_path}")
        return df

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Public Class Methods
    # ////////////////////////////////////////////////////////////////////////
    def build_cache(self):
        """Populate all required datasets and caches."""
        # IN PROGRESS---

        # Imports and exports
        ca_export, ba_to_ba_export = self.preprocess_cer_rec()

    def clear_staged_cache(self, dataset: Optional[str] = None) -> int:
        """
        Clear staged Parquet files from the local cache directory.

        Parameters
        ----------
        dataset : str, optional
            If provided (e.g., 'eia860', 'eia923', 'cer'),
            only clears parquet files for that specific dataset.
            If None, clears all staged parquet files.

        Returns
        -------
        int
            The number of parquet files deleted.

        Examples
        -------
        >>> data.clear_staged_cache()                   # wipe out everything
        >>> data.clear_staged_cache(dataset="eia860")   # only EIA860 files
        """
        staging_path = Path(self.staged_dir)
        if not staging_path.exists():
            self.logging.info(
                f"Staging directory does not exist: {staging_path}"
            )
            return 0

        # Determine search pattern based on dataset scope
        pattern = f"{dataset}_*.parquet" if dataset else "*.parquet"

        deleted_count = 0
        for parquet_file in staging_path.glob(pattern):
            try:
                parquet_file.unlink()
                deleted_count += 1
            except Exception as e:
                self.logger.error(
                    f"Failed to delete {parquet_file.name}: {e}"
                )

        scope_msg = f"for dataset '{dataset}'" if dataset else "across all datasets"
        self.logger.info(
            f"Successfully cleared {deleted_count} staged Parquet file(s) {scope_msg} in {staging_path}."
        )

        return deleted_count

    def find_file_in_folder(self,
                            folder_path: str | Path,
                            file_pattern_match: list[str] | tuple[str, ...],
                            return_name: bool = True,
                            ) -> Path | None | tuple[Path | None, str | None]:
        """Search a folder for files whose filenames contain all target substrings.

        Parameters
        ----------
        folder_path : str | Path
            Directory path to search.
        file_pattern_match : list[str] | tuple[str, ...]
            Substrings that must all appear in a file's name.
        return_name : bool, optional
            If True, return ``(file_path, file_name)``; otherwise return
            ``file_path``.

        Returns
        -------
        Path | None | tuple[Path | None, str | None]
            Matched file path (and filename string if ``return_name=True``), or
            ``None`` (or ``(None, None)``) if no file matches.
        """
        target_dir = Path(folder_path)
        if not target_dir.is_dir():
            self.logger.warning(f"Directory does not exist: {target_dir}")
            return (None, None) if return_name else None

        matches: list[Path] = []
        for entry in sorted(target_dir.iterdir()):
            if not entry.is_file():
                continue
            # Skip Excel / Office temporary lock files (e.g., ~$EIA923_...xlsx)
            if entry.name.startswith("~$"):
                continue
            if all(pat in entry.name for pat in file_pattern_match):
                matches.append(entry)

        if not matches:
            return (None, None) if return_name else None

        if len(matches) > 1:
            self.logger.info(
                f"Multiple files matched {list(file_pattern_match)} in {target_dir}; "
                f"using '{matches[-1].name}'."
            )

        matched_path = matches[-1]
        if return_name:
            return matched_path, matched_path.name
        return matched_path

    # ==========================================
    # PILLAR 1: Data Readers
    # ==========================================
    def generation_years(self) -> list[int]:
        """Return sorted unique generation and inventory years from model specs."""
        years: list[int] = []

        eia_year = getattr(self.config, "eia_gen_year", None)
        if eia_year is not None and not self._is_missing(eia_year):
            years.append(int(eia_year))

        if bool(getattr(self.config, "include_renewable_generation", False)):
            years.append(2016)
        if bool(getattr(self.config, "include_netl_water", False)):
            years.append(2016)

        inv_interest = getattr(self.config, "inventories_of_interest", None)
        if isinstance(inv_interest, dict):
            for val in inv_interest.values():
                if val is not None and not self._is_missing(val):
                    years.append(int(val))

        return sorted(set(years))

    def get_census_dir(self) -> Path:
        return self.data_root / "census"

    def get_cer_dir(self) -> Path:
        return self.data_root / "cer_rec"

    def get_coal_transport_cache_name(self, model_year, eia_year):
        """Build Zstd Parquet cache path scoped to EIA year for 2023."""
        if model_year == 2023:
            if eia_year is None:
                raise ValueError("gen_year is required when target_year is 2023.")
            return f"coal_transport_2023_{int(eia_year)}.parquet"
        return f"coal_transport_{model_year}.parquet"

    def get_eia7a_dir(self, year: Optional[int] = None) -> Path:
        """Resolve the EIA-7A data store directory for any specified year (defaults to EIA generation year)."""
        # EIA-7A, "Annual Survey of Coal Production and Preparation"
        target_year = year if year is not None else self.config.eia_gen_year
        return self.data_root / f"f7a_{target_year}"

    def get_eia860_dir(self, year: Optional[int] = None) -> Path:
        """Resolve the EIA-860 data store directory for any specified year (defaults to EIA generation year)."""
        target_year = year if year is not None else self.config.eia_gen_year
        return self.data_root / f"eia860_{target_year}"

    def get_eia923_dir(self, year: Optional[int] = None) -> Path:
        """Resolve the EIA-923 data store directory for any specified year (defaults to EIA generation year)."""
        target_year = year if year is not None else self.config.eia_gen_year
        return self.data_root / f"f923_{target_year}"

    def get_eia930_dir(self) -> Path:
        """Resolve the EIA-930 data store directory."""
        return self.data_root / "eia930"

    def get_eia_bulk_data_dir(self) -> Path:
        """Resolve the EIA's U.S. Electric System Operating Data bulk data store directory."""
        return self.data_root / "bulk_data"

    def get_eia_td_dir(self, year: Optional[int] = None) -> Path:
        """Resolve the EIA's state electricity profile data store directory for any specified year (defaults to EIA generation year)."""
        target_year = year if year is not None else self.config.eia_gen_year
        return self.data_root / f"t_and_d_{target_year}"

    def get_energyfutures_dir(self) -> Path:
        """Resolve the CER-REC Energy Futures data store directory."""
        return self.data_root / "energyfutures"

    def get_epa_cems_dir(self, year: Optional[int] = None) -> Path:
        """Resolve the EPA's CEMS data store directory for any specified year (defaults to EIA generation year)."""
        target_year = year if year is not None else self.config.eia_gen_year
        return self.data_root / f"epacems{target_year}"

    def get_fedcommons_dir(self) -> Path:
        """Resolve the Federal LCA Commons data store directory."""
        return self.data_root / "fedcommons"

    def get_frs_bridges_dir(self) -> Path:
        """Resolve the Federal Registry Service bridge file data store directory."""
        return self.data_root / "FRS_bridges"

    def get_netl_dir(self) -> Path:
        """Resolve the NETL data store directory."""
        return self.data_root / "netl"

    def get_nrl_dir(self) -> Path:
        """Resolve the NLR data store directory."""
        return self.data_root / "nlr"

    def get_output_dir(self) -> Path:
        """Resolve the output directory (where LCI JSON-LD files go)."""
        return self.data_root / "output"

    def get_packaged_data_path(self, relative_filename: str) -> Path:
        """Safely resolve a path to a bundled data file within the electricitylci package."""
        # Point to the root package and navigate into your data directory
        package_data_ref = files("electricitylci").joinpath(
            "data", relative_filename
        )

        # as_file() ensures a concrete filesystem Path is available
        # (even inside zip/wheels)
        with as_file(package_data_ref) as resolved_path:
            return resolved_path

    def load_cer_rec(self) -> pd.DataFrame:
        """Load the Annual Electricity Export Flows to the U.S. published by
        Canada Energy Regulator.

        Returns
        -------
        pandas.DataFrame
            A data frame with six columns:

            - 'Date' (int): year
            - 'Volume (MW.h)' (float): exchange amount
            - 'Province (Eng. / Ang.)' (str): Canadian province (English)
            - 'Destination (Eng. / Ang.)' (str): US destination (English)
            - 'Province (Fra.)' (str): Canadian province (French)
            - 'Destination (Fra.)' (str): US destination (French)

        Notes
        -----
        Source: https://www.cer-rec.gc.ca/en/data-analysis/energy-commodities/electricity/statistics/electricity-trade-summary/index.html
        """
        cer_rec_path = Path(self.cer_rec_url)
        file_name = cer_rec_path.name
        out_dir = self.get_cer_dir()
        file_path = out_dir / file_name

        if not file_path.exists():
            self.download_cer_rec_data()

        if file_path.exists():
            df = pd.read_excel(
                file_path, sheet_name='Fig. 2', dtype_backend="pyarrow"
            )
            return df
        else:
            raise OSError("Failed to access file, %s" % file_path)

    def load_coal_mining_lci(self,
                             year: int | None = None,
                             force_reprocess: bool = False,
                             ) -> pd.DataFrame:
        """Load and stage NETL coal mining LCI (per kg of coal processed at mine)."""
        target_year = int(
            year if year is not None else self.config.coal_model_year
        )
        if target_year not in COAL_MODEL_YEARS:
            raise ValueError(
                f"Unsupported coal mining LCI year {target_year}; "
                f"expected one of {COAL_MODEL_YEARS}."
            )

        parquet_name = f"coal_mining_lci_{target_year}.parquet"
        cache_path = self.staged_dir / parquet_name

        if cache_path.exists() and not force_reprocess:
            self.logger.info(
                f"Returned cached coal mining LCI for {target_year}"
            )
            return pd.read_parquet(
                cache_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        # NOTE: this is a packaged dataset with the repo.
        raw_path = self.get_packaged_data_path(
            f"coal/{target_year}/coal_mining_lci.csv"
        )
        if target_year == 2023:
            self.logger.info("Reading 2023 coal model mining inventory")
            cm_df = pd.read_csv(raw_path, low_memory=False)
            cm_df = self._map_coal_mining_fedelemflows(cm_df)
        else:  # target_year == 2020
            self.logger.info("Reading 2020 coal model mining inventory")
            cm_df = pd.read_csv(raw_path, low_memory=False)
            cm_df = cm_df.drop(columns=["flow.@type"], errors="ignore").rename(
                columns={
                    "flow.categoryPath": "Compartment",
                    "flow.name": "FlowName",
                    "flow.refUnit": "Unit",
                    "flow.flowType": "FlowType",
                    "Scenario": "Coal Code",
                    "flow.@id": "FlowUUID",
                    "p50": "Results",
                }
            )
            cm_df["Compartment"] = cm_df["Compartment"].map(
                self.fedefl.parse_category_path)

        cm_df = self.fedefl.assign_prime_context(cm_df).reset_index(drop=True)
        cm_df = self._save_staged_parquet(cm_df, parquet_name)
        return cm_df

    def load_coal_transport_2020_lci(self,
                                     force_reprocess: bool = False,
                                     ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Load 2020 coal transport mode factors (per kg*km) and flowmapping sheet."""
        factors_pq_name =  "coal_transport_factors_2020.parquet"
        map_pq_name = "coal_transport_flowmap_2020.parquet"
        factors_cache = self.staged_dir / factors_pq_name
        map_cache = self.staged_dir / map_pq_name

        if (
            not force_reprocess
            and factors_cache.is_file()
            and map_cache.is_file()
        ):
            factors_df = pd.read_parquet(
                factors_cache, engine="pyarrow", dtype_backend="pyarrow"
            )
            map_df = pd.read_parquet(
                map_cache, engine="pyarrow", dtype_backend="pyarrow"
            )
            return factors_df, map_df

        xlsx_path = self.get_packaged_data_path(
            "Coal_model_transportation_inventory.xlsx"
        )
        if not xlsx_path.is_file():
            raise FileNotFoundError(
                f"Missing 2020 coal transportation workbook: {xlsx_path!s}"
            )

        engine = self._resolve_excel_engine()
        factors_df = pd.read_excel(
            xlsx_path, sheet_name="transportation", engine=engine)
        factors_df = factors_df.rename(columns={"Modes": "coal_source_code"})
        factors_df["coal_source_code"] = self._normalize_transport_codes(
            factors_df["coal_source_code"]
        )

        map_df = pd.read_excel(
            xlsx_path, sheet_name="flowmapping", engine=engine)

        self.logger.info(f"Caching {factors_pq_name}")
        factors_df = self._save_staged_parquet(factors_df, factors_pq_name)

        self.logger.info(f"Caching {map_pq_name}")
        map_df = self._save_staged_parquet(map_df, map_pq_name)
        return factors_df, map_df

    def load_coal_transport_2023_lci(self,
                                     coal_xlsx: str | Path | None = None,
                                     force_reprocess: bool = False,
                                     ) -> pd.DataFrame:
        """Load and stage 2023 NETL coal transportation emission factors (units per kg*km)."""
        parquet_name = "coal_transport_lci_2023.parquet"
        cache_path = self.staged_dir / parquet_name

        if cache_path.exists() and not force_reprocess and coal_xlsx is None:
            self.logger.info(f"Reading cached {parquet_name}")
            return pd.read_parquet(
                cache_path, engine="pyarrow", dtype_backend="pyarrow")

        if coal_xlsx is not None and str(coal_xlsx).strip():
            xlsx_path = Path(coal_xlsx)
        else:
            netl_dir = self.get_netl_dir()
            xlsx_path = netl_dir / DEFAULT_2023_TRANSPORT_XLSX

            if not xlsx_path.is_file():
                netl_dir.mkdir(parents=True, exist_ok=True)
                is_good, downloaded_name = download_edx(
                    EDX_2023_TRANSPORT_RESOURCE,
                    self.config.edx_api_key,
                    str(netl_dir),
                )
                if is_good and downloaded_name:
                    xlsx_path = netl_dir / downloaded_name

        if not xlsx_path.is_file():
            edx_url = (
                f"https://edx.netl.doe.gov/dataset/{EDX_2023_TRANSPORT_PACKAGE}"
                f"/resource/{EDX_2023_TRANSPORT_RESOURCE}"
            )
            raise FileNotFoundError(
                "Failed to acquire NETL transportation inventory! "
                f"If you do not have an EDX API key, manually download the resource here: "
                f"{edx_url}; copy it to your local data directory ({xlsx_path.parent}), "
                "and re-run the model."
            )

        excel_engine = self._resolve_excel_engine()

        # Load the flow mapping dataset once to get the 41 air emissions we
        # want and pass it to the private processing method.
        flow_map_path = self.get_packaged_data_path(
            "Coal_model_transportation_inventory.xlsx")
        flow_map_df = pd.read_excel(
            flow_map_path,
            sheet_name="flowmapping",
            usecols="C:F",
            engine=excel_engine,
        )

        self.logger.info(
            f"Generating 2023 coal transportation inventory data from {xlsx_path.name}"
        )
        frames: list[pd.DataFrame] = []

        for sheet in COAL_TRANSPORT_WORKSHEETS:
            trans_df = pd.read_excel(
                xlsx_path,
                sheet_name=sheet,
                skiprows=2,
                usecols="H:J,L",
                engine=excel_engine,
            )
            trans_df.columns = [
                re.sub(r"\.1$", "", str(c)).strip() for c in trans_df.columns]
            trans_df["Compartment"] = (
                trans_df["Category"]
                .astype("string")
                .str.replace("Elementary Flows/", "", regex=False)
                .str.strip()
            )
            processed = self._process_coal_transport_2023_lci(
                trans_df, flow_map_df, sheet)
            frames.append(processed)

        t_emissions = pd.concat(frames, ignore_index=True)
        t_emissions["coal_source_code"] = (
            t_emissions["coal_source_code"]
            .astype("string")
            .str.strip()
            .replace(COAL_TRANSPORT_DICT)
            .astype("string[pyarrow]")
        )

        self.logger.info(f"Caching coal transport LCI to {parquet_name}")
        t_emissions = self._save_staged_parquet(t_emissions, parquet_name)
        return t_emissions

    def load_coal_transportation(self,
                                 model_year: int | None = None,
                                 eia_year: int | None = None,
                                 force_reprocess: bool = False,
                                 ) -> pd.DataFrame:
        """Load coal transportation functional unit data (kg * km) by plant and mode based on given coal model year and EIA dataset year."""
        target_year = int(
            model_year if model_year is not None else self.config.coal_model_year
        )
        if target_year not in COAL_MODEL_YEARS:
            raise ValueError(
                f"Unsupported coal transportation year {target_year}; "
                f"expected one of {COAL_MODEL_YEARS}."
            )
        gen_year = int(
            eia_year if eia_year is not None else self.config.eia_gen_year
        )

        parquet_name = self.get_coal_transport_cache_name(target_year, gen_year)
        cache_path = self.staged_dir / parquet_name

        if cache_path.exists() and not force_reprocess:
            self.logger.info(f"Reading data from cache, {parquet_name}")
            return pd.read_parquet(
                cache_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        # NOTE: this is the repo data folder.
        data_dir = self.get_packaged_data_path("")

        if target_year == 2020:
            self.logger.info(
                "Using 2016 coal baseline transportation distance data.")
            abb_path = data_dir / "2016_Coal_Trans_By_Plant_ABB_Data.csv"
            df = pd.read_csv(abb_path, low_memory=False)
            melted = df.melt(
                id_vars=["Plant Government ID"],
                var_name="Transport",
                value_name="value",
            )
            # NOTE: the 2016 transportation functional unit is ton*miles;
            # convert to kg*km
            melted["quantity"] = pd.to_numeric(
                melted["value"], errors="coerce"
            ) * convert_factor("short_ton*mi", "kg*km")
            out = pd.DataFrame(
                {
                    "plant_id": melted["Plant Government ID"].astype("string").str.strip(),
                    "coal_source_code": self._normalize_transport_codes(melted["Transport"]),
                    "quantity": melted["quantity"].astype("float64"),
                }
            )
        else:  # target_year == 2023
            self.logger.info(
                "Using 2023 coal model transportation distance data.")
            raw_2023 = self._make_2023_coal_transport_data(gen_year).copy()

            available_modes = [
                m for m in COAL_TRANSPORT_MODES if m in raw_2023.columns]
            melted = raw_2023.melt(
                id_vars=["plant_id"],
                value_vars=available_modes,
                var_name="coal_source_code",
                value_name="value",
            )
            melted["plant_id"] = melted["plant_id"].astype("string").str.strip()
            melted["value"] = pd.to_numeric(melted["value"], errors="coerce")

            out = (
                melted.groupby(
                    ["plant_id", "coal_source_code"],
                    as_index=False,
                    dropna=False)["value"]
                .sum()
                .rename(columns={"value": "quantity"})
            )
            out["quantity"] = out["quantity"].astype("float64")

        out = out.dropna(
            subset=["plant_id", "coal_source_code", "quantity"]).reset_index(drop=True)
        out["plant_id"] = out["plant_id"].astype("string[pyarrow]")
        out["coal_source_code"] = out["coal_source_code"].astype("string[pyarrow]")
        out["quantity"] = out["quantity"].astype("float64")

        self.logger.info(f"Caching coal transportation to {parquet_name}")
        out = self._safe_convert_to_pyarrow(out)
        out.to_parquet(cache_path, engine="pyarrow", compression="zstd", index=False)
        return out

    def load_county_fips_reference(self,
                                   vintage: int = 2020,
                                   force_reprocess: bool = False,
                                   ) -> pd.DataFrame:
        """Load U.S. county FIPS reference data for ``2020`` (current) or ``2010`` (legacy).

        Stages ``county_fips_{vintage}.parquet`` (Zstd-compressed) in census
        subfolder located in ``self.staged_dir``.
        """
        if vintage not in self.COUNTY_FIPS_URLS:
            raise ValueError(
                f"Unsupported county FIPS vintage {vintage!r}; expected 2010 or 2020."
            )

        parquet_name = f"county_fips_{vintage}.parquet"
        parquet_path = self.staged_dir / parquet_name

        if parquet_path.exists() and not force_reprocess:
            self.logger.info("Reading Census FIPS from local parquet file")
            return pd.read_parquet(
                parquet_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        # Read URL, text file separator and header row index from class dict;
        # Look for local copy of the text file.
        source_dir = self.get_census_dir()
        src_arg, sep, header = self.COUNTY_FIPS_URLS[vintage]
        source_name = Path(src_arg).name
        source_path, _ = self.find_file_in_folder(
            source_dir, [source_name], True
        )

        # Download the text file is the parent folder or expected file does not
        # exist.
        if not source_dir.exists() or source_path is None:
            self.logger.info(f"Downloading Census FIPS for {vintage}")
            source_dir.mkdir(parents=True, exist_ok=True)
            self.download_census_fips(vintage)
            source_path, _ = self.find_file_in_folder(
                source_dir, [source_name], True
            )

        self.logger.info("Reading Census FIPS from local text file.")
        raw_df = pd.read_csv(
            source_path,
            sep=sep,
            header=header,
            dtype=str,
            keep_default_na=False,
            encoding="utf-8",
            encoding_errors="replace",
        )

        # Manually assign the 2010 headers.
        if header is None:
            raw_df.columns = [
                "state_abbrev",
                "state_fips",
                "county_fips",
                "county_name_raw",
                "classfp",
            ]
            df = raw_df
        else:
            df = self._clean_df_column_names(raw_df).rename(
                columns={
                    "state": "state_abbrev",
                    "statefp": "state_fips",
                    "countyfp": "county_fips",
                    "countyname": "county_name_raw",
                }
            )

        state_fp = df["state_fips"].astype("string").str.strip().str.zfill(2)
        county_3 = df["county_fips"].astype("string").str.strip().str.zfill(3)
        raw_name = df["county_name_raw"].astype("string").str.strip()

        out = pd.DataFrame(
            {
                "state_abbrev": df["state_abbrev"].astype("string").str.strip().str.upper(),
                "state_fips": state_fp.astype("string[pyarrow]"),
                "county_fips": (state_fp + county_3).astype("string[pyarrow]"),
                "county_name_raw": raw_name.astype("string[pyarrow]"),
                "county_name": self._clean_county_name(raw_name),
            }
        )
        self.logger.info(f"Staged {vintage} Census FIPS to parquet")
        out = self._save_staged_parquet(out, parquet_name)
        return out

    def load_eia860_sheet(
        self,
        dataset_key: str,
        year: Optional[int] = None,
        header: Optional[int] = None,
        columns: Optional[list[str]] = None,
        force_reprocess: bool = False,
    ) -> pd.DataFrame:
        """Read an EIA-860 worksheet, apply legacy column/note sanitization,
        and stage as a Zstd Parquet file.

        Examples
        --------
        >>> # Reproduce `eia860_balancing_authority` method
        >>> ba_cols = [
        ...     'plant_id',
        ...     'state',
        ...     'nerc_region',
        ...     'balancing_authority_code',
        ...     'balancing_authority_name'
        ... ]
        >>> df = data.load_eia860_sheet('plant', 2023, columns=ba_cols)
        """
        if dataset_key not in self.SUPPORTED_EIA860_DATASETS:
            raise KeyError(
                f"Unknown EIA-860 dataset '{dataset_key}'. "
                f"Valid keys: {self.eia860_dataset_keys}"
            )

        target_year = year if year is not None else self.config.eia_gen_year
        parquet_name = f"eia860_{target_year}_{dataset_key}.parquet"
        parquet_path = self.staged_dir / parquet_name

        if not force_reprocess and parquet_path.is_file():
            return pd.read_parquet(
                parquet_path,
                columns=columns,
                dtype_backend="pyarrow",
            )

        try:
            xlsx_path = self.get_eia860_workbook_path(dataset_key, target_year)
        except FileNotFoundError:
            self.logger.info(f"Downloading EIA860 data for year {target_year}")
            self.download_eia860_data(target_year)
            xlsx_path = self.get_eia860_workbook_path(dataset_key, target_year)

        sheet_name = self.get_eia860_sheet_name(dataset_key, target_year)

        # Default header offset.
        if header is None:
            if target_year == 2010:
                header = 0  # Row 1 is header
            else:
                header = 1

        # NOTE: calamine is the preferred engine for both .xls and .xlsx
        # NOTE: omit converting "Utility ID" to string; it reads as object
        #       and pyarrow will automatically convert it to int.
        df = pd.read_excel(
            xlsx_path,
            sheet_name=sheet_name,
            header=header,
            na_values=[".", " "],
            dtype={
                "Plant Code": str, "Plant Id": str,     # avoid weird codes: 1G
            }
        )

        # Post-pone applying pyarrow backend due to table notes.
        df = self._remove_table_note(df)
        df = self._clean_eia860_columns(df, year=target_year)
        df = self._save_staged_parquet(df, parquet_name)

        return df[columns] if columns is not None else df

    def get_eia860_sheet_name(self, dataset_key: str, year: int) -> str:
        """Resolves vintage-specific worksheet names (e.g., 'boiler' in 2011 vs 'Boiler Info & Design Parameters' in 2013+)."""

        if dataset_key == 'plant':
            return 0   # always the first sheet in the workbook

        # Generator workbooks shift across eras:
        if dataset_key.startswith("generator"):
            if year == 2010:
                if "operable" in dataset_key: return "Exist"
                if "proposed" in dataset_key: return "Prop"
                if "retired" in dataset_key: return "Ret_IP"
            elif year == 2011:
                if "operable" in dataset_key: return "operable"
                if "proposed" in dataset_key: return "proposed"
                if "retired" in dataset_key: return "retired & canceled"
            else:
                if "operable" in dataset_key: return "Operable"
                if "proposed" in dataset_key: return "Proposed"
                if "retired" in dataset_key: return "Retired and Canceled"

        # Environmental Association (6_1) tabs
        if dataset_key.startswith("enviro_assoc"):
            # Pollutant control sheets (Particulate, SO2, NOx, Mercury) did not exist prior to 2013
            pollutant_sheets = {
                "enviro_assoc_particulate",
                "enviro_assoc_so2",
                "enviro_assoc_nox",
                "enviro_assoc_mercury",
            }
            if dataset_key in pollutant_sheets and year < 2013:
                raise ValueError(
                    f"EIA-860 pollutant control worksheet '{dataset_key}' was not "
                    f"introduced until 2013 and is not available for vintage {year}."
                )

            # Map historical tab variations for boiler generator, cooling,
            # and stack flue.
            if year == 2010:
                mapping = {
                    "enviro_assoc_boiler_gen": "Boiler_Gen",
                    "enviro_assoc_cooling": "Boiler_Cool",
                    "enviro_assoc_stack": "Boiler_StackFlue",
                }
            elif year == 2011:
                mapping = {
                    "enviro_assoc_boiler_gen": "boiler_gen",
                    "enviro_assoc_cooling": "boiler_cool",
                    "enviro_assoc_stack": "boiler_stackflue",
                }
            elif year == 2012:
                mapping = {
                    "enviro_assoc_boiler_gen": "Boiler Generator",
                    "enviro_assoc_cooling": "Boiler Cooler",
                    "enviro_assoc_stack": "Boiler Stack Flue",
                }
            else:
                mapping = {
                    "enviro_assoc_boiler_gen": "Boiler Generator",
                    "enviro_assoc_cooling": "Boiler Cooling",
                    "enviro_assoc_stack": "Boiler Stack Flue",
                    "enviro_assoc_particulate": "Boiler Particulate",
                    "enviro_assoc_so2": "Boiler SO2",
                    "enviro_assoc_nox": "Boiler NOx",
                    "enviro_assoc_mercury": "Boiler Mercury",
                }
            if dataset_key not in mapping:
                raise KeyError(f"Unknown EnviroAssoc dataset key: {dataset_key}")
            return mapping[dataset_key]

        if dataset_key == "enviro_equip_boiler_design":
            if year == 2011:
                return "boiler"
            elif year == 2010 or year == 2012:
                return "Boiler"
            else:
                return "Boiler Info & Design Parameters"

        sheet_mapping = {
            "plant": "Plant",
            "generator_operable": "Operable",
            "generator_proposed": "Proposed",
            "generator_retired": "Retired and Canceled",
            # EnviroAssoc (6_1)
            "enviro_assoc_boiler_gen": "Boiler Generator",
            "enviro_assoc_cooling": "Boiler Cooling",
            "enviro_assoc_stack": "Boiler Stack Flue",
            "enviro_assoc_particulate": "Boiler Particulate",
            "enviro_assoc_so2": "Boiler SO2",
            "enviro_assoc_nox": "Boiler NOx",
            "enviro_assoc_mercury": "Boiler Mercury",
            # EnviroEquip (6_2)
            "enviro_equip_standards": "Emission Standards & Strategies",
            "enviro_equip_cooling": "Cooling",
            "enviro_equip_particulate": "Flue Gas Particulate",
            "enviro_equip_fgd": "Flue Gas Desulfurization",
            "enviro_equip_stack": "Stack Flue",
        }
        return sheet_mapping.get(dataset_key, 0)

    def get_eia860_workbook_path(self, dataset_key: str, year: int) -> Path:
        """Dynamically resolve the correct EIA-860 workbook path, gracefully
        handling the lack of numeric prefixes (e.g., '2___', '3_1_') in
        pre-2013 archives (2012 and earlier).
        """
        eia_dir = self.get_eia860_dir(year)

        # Build patterns based on vintage era
        if year <= 2012:
            if dataset_key == "plant":
                patterns = [f"*Plant*Y{year}.xls*", f"*Plant*_{year}.xls*", f"*Plant*.xlsx"]
            elif dataset_key.startswith("generator"):
                patterns = [f"*Generator*Y{year}.xls*", f"*Generator*_{year}.xlsx", f"*Generator*.xls*"]
            elif dataset_key.startswith("enviro_assoc"):
                patterns = [f"*EnviroAssoc*Y{year}.xls*", f"*EnviroAssoc*_{year}.xls*", f"*EnviroAssoc*.xls*"]
            elif dataset_key.startswith("enviro_equip"):
                patterns = [f"*EnviroEquip*Y{year}.xls*", f"*EnviroEquip*_{year}.xls*", f"*EnviroEquip*.xls*"]
            else:
                patterns = [f"*{dataset_key}*Y{year}.xls*"]
        else:
            if dataset_key == "plant":
                pattern = "2___Plant"
            elif dataset_key.startswith("generator"):
                pattern = "3_1_Generator"
            elif dataset_key.startswith("enviro_assoc"):
                pattern = "6_1_EnviroAssoc"
            elif dataset_key.startswith("enviro_equip"):
                pattern = "6_2_EnviroEquip"
            else:
                pattern = dataset_key
            patterns = [f"*{pattern}*Y{year}.xlsx"]

        # Search for matching files on disk
        matches = []
        for pat in patterns:
            found = list(eia_dir.glob(pat))
            valid_found = [p for p in found if not p.name.startswith("~$")]
            matches.extend(valid_found)
            if matches:
                break

        # Broad fallback if exact patterns miss
        if not matches:
            fallback_found = list(eia_dir.glob(f"*{year}*.xls*"))
            matches = [p for p in fallback_found if not p.name.startswith("~$")]

        if not matches:
            raise FileNotFoundError(
                f"Could not find EIA-860 workbook for dataset '{dataset_key}' "
                f"vintage {year} in {eia_dir}"
            )

        return matches[0]

    def load_eia923_boiler_fuel(self,
                                year: int,
                                force_reprocess: bool = False,
                                ) -> pd.DataFrame:
        """Load EIA-923 Page 3 (Boiler Fuel Data) for ``year``.

        Checks ``self.staged_dir`` for ``eia923_boiler_fuel_{year}.parquet``
        first. When absent or ``force_reprocess=True``, reads
        ``Page 3 Boiler Fuel Data`` from the EIA-923 workbook, normalizes
        identifiers, converts to PyArrow dtypes, and writes a Zstd-compressed
        Parquet cache.

        Parameters
        ----------
        year : int
            Four-digit Form EIA-923 year.
        force_reprocess : bool, optional
            If True, re-read the Excel workbook and overwrite the staged Parquet
            file. By default False.

        Returns
        -------
        pd.DataFrame
            PyArrow-backed DataFrame of EIA-923 boiler fuel data for ``year``.

        Notes
        -----
        Several numeric fields are stored as strings (e.g.,
        'quantity_of_fuel_consumed', 'mmbtu_per_unit', 'sulfur_content', 'ash_content')
        """
        return self._stage_eia923_table(
            year=year,
            cache_stem="eia923_boiler_fuel",
            sheet_name="Page 3 Boiler Fuel Data",
            skiprows=5,
            excel_dtypes={
                "Plant Id": str,
                "Plant ID": str,
                "YEAR": str,
                "NAICS Code": str,
                "Boiler ID": str,
            },
            postprocess=self._postprocess_boiler_fuel,
            force_reprocess=force_reprocess,
        )

    def load_eia923_fuel_receipts(self,
                                  year: int,
                                  force_reprocess: bool = False,
                                  fuel_groups: list[str] | tuple[str, ...] | None = None,
                                  ) -> pd.DataFrame:
        """Load EIA-923 Page 5 (Fuel Receipts and Costs) data for ``year``.

        Checks ``self.staged_dir`` for a cached Zstd Parquet file first.
        If absent (or ``force_reprocess=True``), ensures the raw EIA-923
        workbook is downloaded, reads and cleans the schedule, converts to
        PyArrow dtypes, and stages the result as Parquet.

        Parameters
        ----------
        year : int
            Four-digit Form EIA-923 year.
        force_reprocess : bool, optional
            If True, re-read the source workbook and overwrite the staged
            Parquet file. By default False.
        fuel_groups : list[str] | tuple[str, ...] | None, optional
            Optional filter on ``fuel_group`` (for example,
            ``["Coal", "Natural Gas"]``).
            Applied after loading from cache or source so the full year remains
            staged on disk.

        Returns
        -------
        pd.DataFrame
            PyArrow-backed DataFrame of EIA-923 fuel receipts for ``year``.
            Columns include:

            -   'average_heat_content' (float), heat content of the fuel in
                millions of Btus per physical unit to the nearest 0.01.
            -   'coalmine_county' (str), Mine Location. County, listed by
                County3 FIPS code or 'IMP' for imported.
            -   'coalmine_msha_id' (str), Mine Safety and Health Administration
                Identification Number.
            -   'coalmine_state' (str), Two-character state abbreviation.
            -   'coalmine_type' (str), Type of mine (e.g., 'S' == Surface).
            -   'energy_source' (str), Fuel code associated with fuel receipt.
                Two or three character alphanumeric (e.g., ANT == Anthracite).
            -   'fuel_group' (str), Coal, Natural Gas, Petroleum, Petroleum Coke
            -   'month' (int), Numeric month (e.g., 'January' == 1).
            -   'plant_id' (str), Plant ID.
            -   'plant_name' (str), Plant name.
            -   'plant_state' (str), Two-character state abbreviation.
            -   'quantity' (int), Consumption of fuel type in physical units
                (e.g., short tons for coal, barrels for oil, mcf for gas).
            -   'year' (int), EIA schedule year (e.g., 2023).
        """
        df = self._stage_eia923_table(
            year=year,
            cache_stem="eia923_fuel_receipts",
            sheet_name="Page 5 Fuel Receipts and Costs",
            skiprows=4,
            usecols="A:E,H:M,P:Q",
            excel_dtypes={
                "Plant Id": str,
                "Plant ID": str,
                "Coalmine MSHA ID": str,
                "Coalmine County": str,
            },
            postprocess=self._postprocess_fuel_receipts,
            force_reprocess=force_reprocess
        )
        if fuel_groups is not None and "fuel_group" in df.columns:
            df = df[df["fuel_group"].isin(fuel_groups)].copy()

        return df

    def load_eia923_generation_and_fuel(self,
                                        year: int,
                                        force_reprocess: bool = False,
                                        ) -> pd.DataFrame:
        """Load EIA-923 Page 1 (Generation and Fuel Data) for ``year``.

        Checks ``self.staged_dir`` for a cached Zstd Parquet file first.
        If absent (or ``force_reprocess=True``), ensures the raw EIA-923
        workbook is downloaded, reads and cleans Page 1, converts to PyArrow
        dtypes, and stages the result as Parquet.

        Parameters
        ----------
        year : int
            Four-digit Form EIA-923 generation year.
        force_reprocess : bool, optional
            If True, re-read the Excel source and overwrite the staged Parquet
            file. By default False.

        Returns
        -------
        pd.DataFrame
            PyArrow-backed DataFrame of EIA-923 generation and fuel data for
            ``year``.

        Notes
        -----
        Several numeric columns are stored as strings (e.g., mmbtuper_unit,
        tot_mmbtu, elec_mmbtu, netgen).
        """
        return self._stage_eia923_table(
            year=year,
            cache_stem="eia923_generation_and_fuel",
            sheet_name="Page 1 Generation and Fuel Data",
            skiprows=5,
            excel_dtypes={
                "Plant Id": str,
                "Plant ID": str,
                "YEAR": str,
                "NAICS Code": str,
            },
            postprocess=self._postprocess_generation_and_fuel,
            force_reprocess=force_reprocess
        )

    def load_eia923_sched8_aec(self,
                               year: int,
                               force_reprocess: bool = False,
                               ) -> pd.DataFrame:
        """Load EIA-923 Schedule 8 Page 8C (Air Emissions Control Info) for
        ``year``.

        Checks ``self.staged_dir`` for a cached Zstd Parquet file first.
        If absent or ``force_reprocess=True``, reads the Schedule 8 workbook
        from ``f923_<year>``, normalizes identifiers, converts to PyArrow
        dtypes, and stages the result as Parquet.

        Parameters
        ----------
        year : int
            Four-digit Form EIA-923 year.
        force_reprocess : bool, optional
            If True, re-read the Excel workbook and overwrite the staged Parquet
            file. By default False.

        Returns
        -------
        pd.DataFrame
            PyArrow-backed DataFrame of Schedule 8 Page 8C air emissions control
            data for ``year``.
        """
        return self._stage_eia923_table(
            year=year,
            cache_stem="eia923_sched8_aec",
            sheet_name="8C Air Emissions Control Info",
            skiprows=4,
            file_pattern_match=("Schedule_8", "xlsx"),
            excel_dtypes={
                "Plant Id": str,
                "Plant ID": str,
                "YEAR": str,
                "NAICS Code": str,
            },
            postprocess=self._postprocess_sched8_aec,
            force_reprocess=force_reprocess,
        )

    def load_eia930_dataset(self, dataset_type: str) -> pd.DataFrame:
        """
        Unified loader for EIA-930 datasets ('net_gen', 'interchange',
        'demand'). Checks local Parquet cache first; if missing, fetches from
        ZIP or API, stages to Parquet, and returns the tidy DataFrame.

        Parameters
        ----------
        dataset_type : str
            The dataset type requested (e.g., 'net_gen', 'interchange' or
            'demand')
        """
        yr = self.config.NETL_IO_trading_year
        parquet_filename = f"eia930_{dataset_type}_{yr}.parquet"
        parquet_path = Path(self.staged_dir) / parquet_filename

        # 1. Return instantly if Parquet cache exists
        if parquet_path.exists():
            self.logger.info(
                f"Loading staged EIA-930 {dataset_type} from cache: "
                f"{parquet_filename}"
            )
            return pd.read_parquet(
                parquet_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        # 2. Otherwise, ingest via configured source (ZIP vs API)
        self.logger.info(
            f"Parquet cache missing for EIA-930 {dataset_type} ({yr}). "
            "Ingesting raw source..."
        )

        if self.config.use_eia_bulk_zip:
            # ZIP ingestion parses all 3 datasets at once; cache all three to
            # avoid redundant work
            self.logger.info(f"Requesting {dataset_type} from bulk zip...")
            df = self._read_bulk_zip_to_tidy(dataset_type, yr)
            df = self._save_staged_parquet(df, parquet_filename)
            return df
        else:
            self.logger.info(f"Requesting {dataset_type} from bulk API...")
            # API ingestion fetches per dataset
            df = self._read_bulk_api_dataset(dataset_type, yr)
            df = self._save_staged_parquet(df, parquet_filename)
            return df

    def load_eia7a_public_coal(self, year):
        """Read public coal Excel workbook from EIA.

        Parameters
        ----------
        year : int
            Data year for public coal inventory.
            Will download the workbook for this year, if not already done so.

        Returns
        -------
        pandas.DataFrame
            Columns include:

            - 'year', same as parameter, year (e.g., 2020)
            - 'msha_id', mine safety and health admin ID (int)
            - 'mine_name', mine name (e.g., John Poe Mine)
            - 'mine_state', U.S. state name (e.g. Alabama)
            - 'mine_county', U.S. county name (e.g., De Kalb)
            - 'mine_status', status code (e.g., Active, Temporarily closed)
            - 'mine_type', mine type (e.g., Surface)
            - 'company_type', company type (e.g., Independent Producer Operator)
            - 'operation_type', operation type (e.g., Mine only, Preparation Plant)
            - 'operating_company', name of company (e.g., Blue Diamond Coal Co)
            - 'operating_company_address', street, state, zip address
            - 'union_code', name of union (e.g., Western Energy Workers)
            - 'coal_supply_region', coal region (e.g., Powder River Basin)
            - 'production_short_tons', coal production (int)
            - 'average_employees', average number of employees (int)
            - 'labor_hours', labor hours (int)

        Notes
        -----
        Includes [Iss230](https://github.com/NETL-RIC/ElectricityLCI/issues/230)
        solution contributed by [Artur Donaldson](https://github.com/artur-donaldson-ocl).
        """
        expected_7a_folder = self.get_eia7a_dir(year)
        if not expected_7a_folder.exists():
            self.logger.info("Downloading EIA public coal Excel workbook")
            self.download_eia7a_data(year)

        eia7a_path = self.find_file_in_folder(
            folder_path=expected_7a_folder,
            file_pattern_match=['coalpublic'],
            return_name=False)
        if eia7a_path is None:
            # TODO: add more info this error message.
            raise FileExistsError(
                f"Failed to find coalpublic{year} Excel document!"
            )

        # Auto-detect Excel format: EIA publishes some years as SpreadsheetML
        # (XML) with a .xls extension, which xlrd>=2 and openpyxl both reject.
        # See https://github.com/USEPA/ElectricityLCI/issues/230
        with open(eia7a_path, 'rb') as f:
            magic = f.read(6)
        if magic[:2] == b'\xd0\xcf':
            engine = 'xlrd'
        elif magic[:4] == b'PK\x03\x04':
            engine = 'openpyxl'
        else:
            eia7a_df = read_spreadsheet_ml(eia7a_path, 'Hist_Coal_Prod', skiprows=3)
            eia7a_df = self._clean_df_column_names(eia7a_df)
            return eia7a_df
        eia7a_df = pd.read_excel(
            eia7a_path,
            sheet_name='Hist_Coal_Prod',
            skiprows=3,
            engine=engine
        )
        eia7a_df = self._clean_df_column_names(eia7a_df)

        return eia7a_df

    def load_eia930_ref_data(self):
        """Read the EIA 930 Reference Table workbook."""
        data_store = self.get_eia930_dir()
        data_path = Path(self.eia930_url)
        data_file = data_path.name
        file_path = data_store / data_file

        if not file_path.is_file():
            data_store.mkdir(parents=True, exist_ok=True)
            download(self.eia930_url, file_path)

        if file_path.is_file():
            df = pd.read_excel(file_path, dtype_backend="pyarrow")
            return df
        else:
            raise OSError("Failed to access file, %s" % file_path)

    def load_energyfutures_data(self):
        """Read the Canadian electricity mix data.

        Notes
        -----
        This method is based on :func:`get_canadian_mix` in import_impacts.py.

        In version 4 (November 2026), it was decided to no longer support the
        old "International_Electricity_Mix.csv" that was used in the 2016
        Electricity Baseline in favor of a single consistent Canadian
        electricity generation dataset.
        """
        # Use the Canadian Energy Futures URL to pull the CSV file name.
        data_path = Path(self.energyfutures_url)
        out_dir = self.get_energyfutures_dir()
        file_path = out_dir / data_path.name
        out_dir.mkdir(parents=True, exist_ok=True)

        if not file_path.is_file():
            download(self.energyfutures_url, file_path)

        if file_path.is_file():
            df = pd.read_csv(
                file_path, dtype_backend="pyarrow", low_memory=False
            )
            return df
        else:
            raise OSError("Failed to access file, %s" % file_path)

    def load_process_metadata(self,
                              metadata_path: Path | str | None = None,
                              ) -> dict[str, Any]:
        """Load and cache openLCA process metadata from ``process_metadata.yml``.

        Notably, generates class variable, ``_process_metadata`` on-the-fly.
        """
        if metadata_path is None and hasattr(self, "_process_metadata"):
            return self._process_metadata

        resolved_path = (
            Path(metadata_path)
            if metadata_path is not None
            else self._resolve_process_metadata_path()
        )
        with resolved_path.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}

        if not isinstance(loaded, dict):
            raise ValueError(
                f"Expected mapping in '{resolved_path}', got {type(loaded).__name__}."
            )

        if metadata_path is None:
            self._process_metadata = loaded
        return loaded

    def load_stewi_facility_parquet(self, inventory_name: str = "eGRID") -> pd.DataFrame:
        """Loads StEWI facility parquet files from the shared parent stewi directory."""
        stewi_dir = self.parent_data_root / "stewi" / "facility"
        pattern = f"{inventory_name}_{self.config.egrid_year}_*.parquet"

        matches = list(stewi_dir.glob(pattern))
        if not matches:
            raise FileNotFoundError(f"No StEWI facility parquet found matching pattern: {pattern}")

        # Load with pyarrow backend for memory efficiency during joins
        return pd.read_parquet(matches[0], dtype_backend="pyarrow")

    def rows_to_tidy(self, rows: list, data_type: str, target_year: int) -> pd.DataFrame:
        """Robustly convert raw EIA 930 API or ZIP JSON rows into a clean tidy DataFrame for the target year, erroring when data type or target year
        have no associated data available."""
        tuple_list = []

        # Define columns upfront based on dataset type to avoid assignment
        # overhead in loop
        is_interchange = (data_type == 'interchange')
        val_col_name = 'interchange' if is_interchange else data_type
        df_cols = ['from_region', 'to_region', 'datetime', val_col_name] if is_interchange else ['region', 'datetime', val_col_name]

        for row in rows:
            data_points = row.get('data', [])
            if not data_points:
                continue

            raw_dates = [x[0] for x in data_points]
            try:
                date_time = self._parse_timestamp(raw_dates)
            except Exception:
                logging.warning(f"Failed to convert timestamps for {row.get('series_id')}")
                continue

            values = [x[1] for x in data_points]
            series_id = row.get('series_id', '')

            # Extract region cleanly based on series naming convention
            if is_interchange:
                try:
                    from_region = series_id.split('-')[0][4:]
                    to_region = series_id.split('-')[1][:-5]
                except IndexError:
                    logging.warning(f"Could not parse interchange regions from series_id: {series_id}")
                    continue

                for dt, val in zip(date_time, values):
                    tuple_list.append((from_region, to_region, dt, val))
            else:
                # Robust extraction for Demand ('D') and Net Generation ('NG')
                try:
                    # Method 1 relies on EIA's dot-driven field schema, and
                    # is generally better, albeit should give identical results
                    # to Method 2.
                    # For example: 'EBA.CISO-ALL.D.H' -> parts[1] is
                    #   'CISO-ALL' -> split('-')[0] is 'CISO'
                    parts = series_id.split('.')
                    region = parts[1].split('-')[0] if len(parts) > 1 else series_id.split('-')[0][4:]
                except Exception:
                    # Method 2 is a slice and dice fingers-crossed method that
                    # assumes the structure 'EBA.REGION-SUBREGION'.
                    region = series_id.split('-')[0][4:]

                for dt, val in zip(date_time, values):
                    tuple_list.append((region, dt, val))

        if not tuple_list:
            raise ValueError(f"No raw data parsed for {data_type}!")

        df = pd.DataFrame(tuple_list, columns=df_cols)

        # Add strict year filter.
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"].dt.year == target_year].copy()

        # Error if no data available for requested year:
        if df.empty:
            raise ValueError(
                "The EIA930 bulk zip archive does not contain any records for "
                f"the target year, {target_year}. Note that recent bulk zip "
                "downloads have a truncated history. Consider using the API "
                "loader or providing a vintage EBA.zip archive for your year."
            )

        # Convert the region codes to pyarrow strings:
        region_cols = ['from_region', 'to_region'] if is_interchange else ['region']
        for col in region_cols:
            df[col] = df[col].astype("string[pyarrow]")

        df[val_col_name] = pd.to_numeric(df[val_col_name], errors="coerce")

        self.logger.info(f"Finished tidying {data_type}")
        return df.convert_dtypes(dtype_backend="pyarrow")

    # ==========================================
    # PILLAR 2: API Downloader Methods
    # ==========================================
    def download_census_fips(self, vintage):
        """Helper method to download the Census county FIPS text file."""
        if vintage in self.COUNTY_FIPS_URLS:
            url, _, _ = self.COUNTY_FIPS_URLS[vintage]
            source_dir = self.get_census_dir()
            source_file = Path(url).name
            source_path = source_dir / source_file
            download(url, source_path)
        else:
            raise ValueError(
                f"Unsupported county FIPS vintage {vintage!r}; "
                "expected 2010 or 2020"
            )

    def download_cer_rec_data(self):
        """Download the Electricity Trade Summary Figure Data workbook.

        Notes
        -----
        Source: https://www.cer-rec.gc.ca/en/data-analysis/energy-commodities/electricity/statistics/electricity-trade-summary/index.html
        """
        cer_rec_path = Path(self.cer_rec_url)
        file_name = cer_rec_path.name
        out_dir = self.get_cer_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        file_path = out_dir / file_name
        return download(self.cer_rec_url, file_path)

    def download_eia_bulk_data(self, dataset: str, year: int) -> Path:
        """Downloads bulk EIA datasets (e.g., demand, netgen, ids) and saves to local store."""
        bulk_dir = self.data_root / "bulk_data"
        bulk_dir.mkdir(parents=True, exist_ok=True)

        target_path = bulk_dir / f"eia_bulk_{dataset}_{year}.json"
        if target_path.is_file():
            return target_path  # Skip if already cached locally

        # Example API retrieval pattern using EIA API key from config
        api_key = self.config.eia_api_key
        url = f"https://api.eia.gov/v2/electricity/.../data?api_key={api_key}&year={year}"

        response = requests.get(url, timeout=60)
        response.raise_for_status()

        target_path.write_bytes(response.content)
        return target_path

    def download_eia7a_data(self, year):
        """Download public coal Excel workbook from EIA.

        Example site for 2020 public coal spreadsheet:
        https://www.eia.gov/coal/data/public/xls/coalpublic2020.xls

        Parameters
        ----------
        year : int
            Year associated with public coal Excel workbook (e.g., 2016).

        Notes
        -----
        Some years are provided in XML format and require re-saving to work with
        the remainder of the code. If you run into troubles with the download,
        see https://github.com/NETL-RIC/ElectricityLCI/issues/230 for a solution.

        Includes [PR341](https://github.com/NETL-RIC/ElectricityLCI/pull/341)
        contributed by [arpitjain099](https://github.com/arpitjain099) (Oct. 2026).

        Replaces coal_upstream.eia_7a_download.
        """
        eia7a_base_url = 'http://www.eia.gov/coal/data/public/xls/'
        name = ('coalpublic{}.xls'.format(year) if year <= 2022 else
                'coalpublic{}.xlsx'.format(year))
        url = eia7a_base_url + name

        try:
            self.logger.info('Downloading EIA 7-A data...')
            eia_7a_file = requests.get(url)
            # Without this, an error page from EIA is saved as the workbook
            # and the failure only shows up later as an unreadable Excel file.
            eia_7a_file.raise_for_status()
            save_path = self.get_eia7a_dir(year)
            save_path.mkdir(parents=True, exist_ok=True)
            file_path = save_path / name
            file_path.write_bytes(eia_7a_file.content)
        except Exception as e:
            self.logger.warning(
                'Error downloading eia-7a (%s): try manually downloading '
                'from %s' % (e, url)
            )

    def download_eia860_data(self, year):
        """
        Download and unzip one year of EIA 860 annual data to a subfolder
        of the data directory.

        Parameters
        ----------
        year : int or str
            The year of data to download and save
        save_path : path or str
            A folder where the zip file contents should be extracted
        """
        current_url = EIA860_BASE_URL + "xls/eia860{}.zip".format(year)
        archive_url = EIA860_BASE_URL + "archive/xls/eia860{}.zip".format(year)

        save_path = self.get_eia860_dir(year)
        save_path.mkdir(parents=True, exist_ok=True)

        # try to download using the most current year url format first.
        try:
            download_unzip(current_url, save_path)
        except ValueError:
            self.logger.info("Attempting archive URL for EIA860 workbook")
            download_unzip(archive_url, save_path)

    def download_eia923_data(self, year):
        """Download and unzip one year of EIA 923 annual data to a subfolder
        of the data directory.

        Parameters
        ----------
        year : int or str
            The year of data to download and save
        save_path : path or str
            A folder where the zip file contents should be extracted

        Notes
        -----
        Source: eia923_generation.eia923_download
        """
        current_url = EIA923_BASE_URL + "xls/f923_{}.zip".format(year)
        archive_url = EIA923_BASE_URL + "archive/xls/f923_{}.zip".format(year)

        # Try download using the current URL format; fallback to archive URL.
        save_path = self.get_eia923_dir(year)
        try:
            download_unzip(current_url, save_path)
        except ValueError:
            download_unzip(archive_url, save_path)

    # ==========================================
    # PILLAR 3: Pre-Processing & Harmonization
    # ==========================================
    def add_balancing_authorities_to_plants(self,
                                            plant_df: pd.DataFrame,
                                            plant_col: str,
                                            year: int,
                                            ) -> tuple[pd.DataFrame, dict[int, str]]:
        """Attach EIA-860 balancing authority columns and return a plant-ID lookup."""
        if plant_col not in plant_df.columns:
            raise KeyError(f"Column '{plant_col}' not found in plant_df.")

        if plant_df.empty:
            return plant_df.copy(), {}

        eia_df = self.load_eia860_sheet(
            "plant",
            year,
            columns=self.EIA860_BA_COLS,
        ).copy()

        ba_name_col = eia_df["Balancing Authority Name"].astype("string").str.strip()

        # Remove rows with no balancing authority name or code.
        eia_df["Balancing Authority Name"] = ba_name_col.mask(
            ba_name_col == "No BA", pd.NA
        )
        eia_df = eia_df.dropna(
            subset=["Balancing Authority Name", "Balancing Authority Code"],
            how="all",
        ).copy()

        # The reference table with BA_Acronym as the index.
        ba_codes = self.preprocess_eia930_ref_data()
        if isinstance(ba_codes, pd.DataFrame) and "BA_Name" in ba_codes.columns:
            ba_name_map = ba_codes["BA_Name"]
        else:
            ba_name_map = ba_codes

        eia_df["Balancing Authority Name"] = (
            eia_df["Balancing Authority Code"].map(ba_name_map)
        )

        eia_df["Plant Id"] = pd.to_numeric(eia_df["Plant Id"], errors="coerce")
        eia_df = eia_df.dropna(subset=["Plant Id"]).copy()
        eia_df["Plant Id"] = eia_df["Plant Id"].astype("int32")
        eia_df = eia_df.drop_duplicates(subset=["Plant Id"], keep="first")

        out_df = plant_df.copy()
        out_df[plant_col] = pd.to_numeric(
            out_df[plant_col], errors="raise").astype("int32")

        eia_plants = set(eia_df["Plant Id"].tolist())
        user_plants = set(out_df[plant_col].tolist())
        missing_plants = user_plants - eia_plants
        if missing_plants:
            self.logger.warning(
                "Found %d plants without balancing authority info!",
                len(missing_plants),
            )

        merged_df = out_df.merge(
            eia_df,
            how="left",
            left_on=plant_col,
            right_on="Plant Id",
        )

        plant_ba_dict: dict[int, str] = {
            int(pid): str(ba_name)
            for pid, ba_name in zip(
                eia_df["Plant Id"].tolist(),
                eia_df["Balancing Authority Name"].tolist(),
            )
            if pd.notna(ba_name) and not (
                isinstance(ba_name, float) and np.isnan(ba_name)
            )
        }

        return self._safe_convert_to_pyarrow(merged_df), plant_ba_dict

    def build_upstream_coal_map(self,
                                year: int,
                                fips_vintage: int = 2020,
                                force_reprocess: bool = False,
                                ) -> pd.DataFrame:
        """Curate plant-level coal source codes, quantities, and heat inputs for ``year`` by combining EIA923 fuel receipts and generation with
        EIA-7A public coal data.

        Stages ``upstream_coal_map_{year}.parquet`` (Zstd-compressed) in
        ``self.staged_dir``.

        Notes
        -----
        Edge cases worth checking on your year data:

        1. Plants with 'RC' on Page 1 but zero coal rows in ``coded``.
        2. Plants in ``coded`` with no matching (plant_id, coal_type) on Page 1.
        """
        parquet_name = f"upstream_coal_map_{year}.parquet"
        parquet_path = self.staged_dir / parquet_name

        if parquet_path.exists() and not force_reprocess:
            self.logger.info(f"Reading data from cache, {parquet_name}")
            return pd.read_parquet(
                parquet_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        receipts = self.load_eia923_fuel_receipts(
            year=year, fuel_groups=("Coal",)
        )
        eia7a = self.load_eia7a_public_coal(year=year)
        fips = self.load_county_fips_reference(vintage=fips_vintage)
        gen_fuel = self.load_eia923_generation_and_fuel(year=year)

        # Tested for 2023.
        # {'msha': 6975, 'county_fips': 871, 'unmatched': 185}
        matched = self._match_coal_supply_regions(receipts, eia7a, fips)
        # Tested 2023: 52 rows dropped without required column data.
        coded = self._assign_netl_basins_and_codes(matched)
        curated = self._apportion_page1_consumption(coded, gen_fuel)

        self.logger.info(
            f"Staging upstream coal map to parquet, {parquet_name}."
        )
        curated = self._save_staged_parquet(curated, parquet_name)
        return curated

    def preprocess_cer_rec(self, force_reprocess: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Process the Annual Electricity Export Flows to the U.S. published by
        Canada Energy Regulator, utilizing staged Parquet files for high
        performance.

        Parameters
        ----------
        force_reprocess : bool, optional
            If true, bypasses existing staged parquet files and re-runs the raw
            processing.

        Returns
        -------
        tuple
            -   pandas.DataFrame: net annual exports by Canadian balancing
                authority (MWh)
            -   pandas.DataFrame: net annual exports by Canadian balancing
                authority to US balancing authority (MWh)

        Notes
        -----
        Canadian province and US region to balancing authority mapping provided
        by NETL. Method based on :func:`_get_ca_imports` from eia_io_trading.py.
        """
        # PREPROCESS
        # Take advantage of pre-processed parquets
        ba_parquet_path = self.staged_dir / "cer_net_exports_by_ba.parquet"
        ca_parquet_path = self.staged_dir / "cer_net_exports_ca_total.parquet"

        if not force_reprocess and ba_parquet_path.is_file() and ca_parquet_path.is_file():
            self.logger.info(
                "Loading staged CER electricity trade data from Parquet..."
            )
            agg_df = pd.read_parquet(ba_parquet_path, dtype_backend="pyarrow")
            agg_ca = pd.read_parquet(ca_parquet_path, dtype_backend="pyarrow")
            return agg_df, agg_ca

        # MAIN PROCESS
        # Map taken from 'CA_ExportSalesSummaryReport.xlsx' developed by NETL.
        CA_BA_MAP = {
            "Alberta":  "AESO",
            "British Columbia": "BCHA",
            "Québec": "HQT",
            "Manitoba": "MHEB",
            "New Brunswick": "NBSO",
            "Nova Scotia": "NSPI",
            "Ontario": "IESO",
            "Saskatchewan": "SPC",
            "Newfoundland and Labrador": "NEWL",
        }
        US_BA_MAP = {
            "Alaska": "BPAT",
            "Arizona": "BPAT",
            "California": "BPAT",
            "Colorado": "BPAT",
            "Idaho": "BPAT",
            "Indiana": "MISO",
            "Kansas": "MISO",
            "Maine": "ISNE",
            "Massachusetts": "ISNE",
            "Michigan": "MISO",
            "Minn / N. Dakota": "MISO",
            "Minnesota": "MISO",
            "Mississippi": "MISO",
            "Montana": "BPAT",
            "Nebraska": "MISO",
            "Nevada": "BPAT",
            "New England-ISO": "ISNE",
            "New Jersey": "PJM",
            "New Mexico": "BPAT",
            "New York": "NYIS",
            "North Dakota": "MISO",
            "Ohio": "PJM",
            "Oregon": "BPAT",
            "Pennsylvania": "PJM",
            "Pennsylvania Jersey Maryland Power Pool": "PJM",
            "Texas": "MISO",
            "Utah": "BPAT",
            "Vermont": "ISNE",
            "Washington": "BPAT",
            "Wyoming": "BPAT",
            "New Hampshire": "ISNE",
            "Florida": "FPL",
            # HOTFIX: missing state maps [2024-03-14; TWD]
            # https://github.com/NETL-RIC/ElectricityLCI/issues/236
            'Illinois': 'MISO',
            'Missouri': 'AECI',
            'South Dakota': 'SWPP',
            'Oklahoma': 'SWPP',
            'Maryland': 'PJM',
            'Arkansas': 'MISO',
        }
        # Read into data frame, which includes six columns:
        # - 'Date' (int): year
        # - 'Volume (MW.h)' (float): exchange amount
        # - 'Province (Eng. / Ang.)' (str): Canadian province
        # - 'Destination (Eng. / Ang.)' (str): US destination
        # - 'Province (Fra.)' (str): Canadian province
        # - 'Destination (Fra.)' (str): US destination
        df = self.load_cer_rec()
        df = df.rename(columns={
            'Volume (MW.h)': 'Volume',
            'Province (Eng. / Ang.)': 'Province',
            'Destination (Eng. / Ang.)': 'Destination',
        })

        # Map balancing authority codes to regions.
        # NOTE: In the Excel workbook from March 2024, there were two
        #       US provinces: Michigan and New York.
        df['ca_ba'] = df['Province'].map(CA_BA_MAP)
        # NOTE: 'Ontario' destination is unmatched, March 2024.
        df['us_ba'] = df['Destination'].map(US_BA_MAP)

        # Aggregate export volumes between CA and US by year
        agg_df = df.groupby(by=['ca_ba', 'us_ba', 'Date'], as_index=False).agg(
            {'Volume': 'sum'})

        # Aggregate export volumes by CA by year
        agg_ca = df.groupby(by=['ca_ba', 'Date'], as_index=False).agg(
            {'Volume': 'sum'}
        )

        # Save cleaned results to compressed parquet files with Pyarrow backend
        agg_df.to_parquet(ba_parquet_path, engine="pyarrow", compression="zstd")
        agg_ca.to_parquet(ca_parquet_path, engine="pyarrow", compression="zstd")

        self.logger.info(
            "Processed Canadian exports from https://www.cer-rec.gc.ca"
        )
        return (agg_df, agg_ca)

    def preprocess_eia930_ref_data(self, force_reprocess: bool = False) -> pd.DataFrame:
        """Process EIA930 Reference Tables data for referencing balancing
        authorities to EIA and FERC regions.

        Parameters
        ----------
        force_reprocess : bool, default False
            If true, bypasses existing staged parquet file and re-runs raw processing.

        Returns
        -------
        pandas.DataFrame
            A data frame with 12 columns and indexed by BA_Acronym.

            - "BA_Name", str
            - "Time Zone", str
            - "EIA_Region_Abbr", str
            - "EIA_Region", str
            - "Generation Only BA", str
            - "Demand by BA Subregion", str
            - "U.S. BA", str
            - "Active BA", str
            - "Activation Date", str
            - "Retirement Date", str
            - "FERC_Region", str
            - "FERC_Region_Abbr", str

        Notes
        -----
        BA-to-FERC mapping is based on an intermediate EIA-to-FERC map,
        which was completed as a part of Electricity Grid Mix Explorer v4.2.
        This is a duplicate method of :func:`read_ba_codes` in utils.py.
        """
        # Take advantage of staged parquet
        parquet_name = "eia930_reference_table.parquet"
        parquet_path = self.staged_dir / parquet_name

        if not force_reprocess and parquet_path.is_file():
            self.logger.info(
                "Loading staged EIA-930 reference table from Parquet..."
            )
            df = pd.read_parquet(parquet_path, dtype_backend="pyarrow")
            return df.set_index("BA_Acronym")

        self.logger.info("Processing raw EIA-930 reference table from Excel...")

        # HOTFIX:
        # Use region abbreviation to avoid naming conflicts [250508; TWD];
        # see also Issue 291.
        EIA_to_FERC = {
            "CAL": "CAISO",
            "CAR": "Southeast",
            "CENT": "SPP",
            "SPSO": "SPP",  # new; double-check [250508; TWD]
            "TEX": "ERCOT",
            "FLA": "Southeast",
            "MIDA": "PJM",
            "MIDW": "MISO",
            "NE": "ISO-NE",
            "NY": "NYISO",
            "NW": "Northwest",
            "SE": "Southeast",
            "SW": "Southwest",
            "TEN": "Southeast",
            # Add Canada and Mexico
            "CAN": "Canada",
            "MEX": "Mexico",
            # Add Alaska and Hawaii [25.05.08; TWD]
            "AKGD": "Alaska",
            "HIOA": "Hawaii",
        }
        FERC_ABBR = {
            "CAISO": "CAISO",
            "ERCOT": "ERCOT",
            "ISO-NE": "ISO-NE",
            "MISO": "MISO",
            "Northwest": "NW",
            "NYISO": "NYISO",
            "PJM": "PJM",
            "Southeast": "SE",
            "Southwest": "SW",
            "SPP": "SPP",
            # Add Canada and Mexico
            "Canada": "CAN",
            "Mexico": "MEX",
            # Add Alaska and Hawaii
            "Alaska": "AK",
            "Hawaii": "HI",
        }
        df = self.load_eia930_ref_data()
        df = df.rename(columns={
            'BA Code': 'BA_Acronym',
            'BA Name': 'BA_Name',
            'Region/Country Code': 'EIA_Region_Abbr',
            'Region/Country Name': 'EIA_Region',
        })

        # HOTFIX: missing BAs [25.05.08; TWD]
        # Sources:
        #   https://www.energy.gov/femp/balancing-authority-lookup-tool
        #   https://bedes.lbl.gov/bedes-online/egrid-subregion-code
        #   https://www.epa.gov/egrid/detailed-data
        #   https://www.timeanddate.com/time/zone/usa/alaska
        tmp_dict = {
            'BA_Acronym': [
                'GRIS', 'AMPL', 'CEA', 'HECO'],
            'BA_Name': [
                'Gridforce South',
                'Anchorage Municipal Light & Power',
                'Chugach Electric Assn Inc',
                'Hawaiian Electric Co Inc'],
            'EIA_Region_Abbr': [
                'SPSO', 'AKGD', 'AKGD', 'HIOA'],
            'EIA_Region': [
                'SPP South',
                'Alaska Grid',
                'Alaska Grid',
                'Oahu Hawaii Power Grid'],
            'U.S. BA': [
                'Yes', 'Yes', 'Yes', 'Yes'],
            'Time Zone': [
                'Central', 'Alaska', 'Alaska', 'Hawaii'],
            'Active BA': [
                'Unknown', 'Unknown', 'Unknown', 'Unknown'],
            'Generation Only BA': [
                'Unknown', 'Unknown', 'Unknown', 'Unknown'],
            'Demand by BA Subregion': [
                'Unknown', 'Unknown', 'Unknown', 'Unknown'],
        }
        # Remove any new codes already represented in the reference table.
        for _code in tmp_dict['BA_Acronym']:
            if _code in df['BA_Acronym'].values:
                _idx = tmp_dict["BA_Acronym"].index(_code)
                for k in tmp_dict.keys():
                    tmp_dict[k].pop(_idx)
        # Append new codes
        df = pd.concat([df, pd.DataFrame(tmp_dict)], ignore_index=True)

        df['FERC_Region'] = df['EIA_Region_Abbr'].map(EIA_to_FERC)
        df['FERC_Region_Abbr'] = df['FERC_Region'].map(FERC_ABBR)

        # Save to staged parquet
        df = self._save_staged_parquet(df, parquet_name)
        self.logger.info(
            "Successfully processed and staged EIA-930 reference table to "
            f"{parquet_name}."
        )

        return df.set_index("BA_Acronym")

    def preprocess_eia_plant_data(self, year: Optional[int] = None) -> pd.DataFrame:
        """Cleans, normalizes columns, and structures raw EIA plant tables into eLCI format."""
        raw_df = self.load_eia860_plant(year)

        # Example harmonization steps:
        # 1. Normalize column names (strip whitespace, lowercase)
        raw_df.columns = [c.strip().lower().replace(" ", "_") for c in raw_df.columns]

        # 2. Filter or map facility metadata to match standard eLCI schema
        # (Translating raw EIA fields into relational dimension structures)
        return raw_df

    def preprocess_energyfutures_data(self, force_reprocess: bool = False) -> pd.DataFrame:
        """Process the Canadian electricity generation data from CER-REC.

        Parameters
        ----------
        force_reprocess : bool, default False
            If True, bypasses existing staged parquet file and re-runs raw processing.

        Returns
        -------
        pandas.DataFrame
            Processed Canadian electricity generation ratios by province, year,
            and fuel category.

        Raises
        ------
        ValueError
            Failed to find reference scenario in the CER-REC CSV file.

        Notes
        -----
        These steps are taken from NETL workbook,
        electricity-generation-2021.xlsx, where a pivot table was
        implemented to calculate the electricity mix percentages for each
        variable (fuel category) from each year and region.

        This method is based on :func:`read_canadian_mix` from
        import_impacts.py.
        """
        # Take advantage of staged parquet files
        parquet_name = f"energyfutures_generation_{self.config.energyfutures_year}.parquet"
        parquet_path = self.staged_dir / parquet_name

        if not force_reprocess and parquet_path.is_file():
            self.logger.info(f"Loading staged Energy Futures generation data for year {self.config.energyfutures_year} from Parquet...")
            return pd.read_parquet(parquet_path, dtype_backend="pyarrow")

        self.logger.info(f"Processing raw Energy Futures generation data for year {self.config.energyfutures_year} from CSV...")
        df = self.load_energyfutures_data()

        # Filter the scenario
        if 'Current Policy' in df['Scenario'].values:
            # 2021
            q_val = 'Current Policy'
        elif 'Current Measures' in df['Scenario'].values:
            # 2023 and 2026
            q_val = 'Current Measures'
        elif 'Reference' in df['Scenario'].values:
            # 2019, 2020
            q_val = 'Reference'
        else:
            raise ValueError("Failed to find reference scenario!")
        df = df.query("Scenario == '%s'" % q_val).copy()

        # Fix the variable column name (found in 2019 CSV)
        df = df.rename(columns={'Variable_English': 'Variable'})

        # Calculate the generation ratio
        # the fuel sums
        a = df.groupby(by=['Year', 'Region', 'Variable']).agg({'Value': "sum"})
        # the region sums
        b = df.groupby(by=['Year', 'Region']).agg({'Value': "sum"})
        b = b.rename(columns={'Value': 'Total'})
        # add region sums to region+fuel sums
        a = a.merge(b, left_index=True, right_index=True)
        # calculate percentages
        a['Generation_Ratio'] = a['Value']/a['Total']
        a = a.reset_index()

        # Map fuel category names
        f_cat_map = {
            'Biomass / Geothermal': 'BIOMASS',
            'Coal & Coke': 'COAL',
            'Hydro / Wave / Tidal': 'HYDRO',
            'Natural Gas':  'GAS',
            'Oil':  'OIL',
            'Solar': 'SOLAR',
            'Uranium':  'NUCLEAR',
            'Wind': 'WIND',
        }
        a['FuelCategory'] = a["Variable"].map(f_cat_map)
        if a['FuelCategory'].isna().sum() > 0:
            self.logger.warning("Failed to match all Canadian fuel categories!")

        # Clean-up unused columns:
        a = a.drop(columns="Variable")
        if "Value" in a.columns:
            a = a.drop(columns="Value")
        if "Total" in a.columns:
            a = a.drop(columns="Total")
        df = a.rename(columns={'Region': 'Subregion'}).copy()

        # Map subregion to BA codes
        # NOTE: Alberta, Saskatchewan (and Mexico and others) are not paired
        #       to a BA because they do not show up in the trading.
        # NOTE: 'Newfoundland and Labrador' has no BA name in BA_Codes.xlsx
        canada_subregion_map = {
            "British Columbia": "BCHA",
            "Quebec": "HQT",
            "Ontario": "IESO",
            "Manitoba": "MHEB",
            "New Brunswick": "NBSO",
            "Newfoundland and Labrador": "NEWL",
        }
        df['Code'] = df["Subregion"].map(canada_subregion_map)
        if df['Code'].isna().sum() > 0:
            m_regions = df[df["Code"].isna()]["Subregion"].unique()
            m_regions = [x for x in m_regions]
            m_regions = ", ".join(m_regions)
            self.logger.warning(
                "Failed to match Canadian regions (%s) to BA code!" % m_regions)

        # Map BA codes to their names.
        ba_codes = self.preprocess_eia930_ref_data()
        df["Balancing Authority Name"] = df["Code"].map(ba_codes["BA_Name"])

        # Clean-up step:
        # Rename columns, drop unused columns, and drop missing rows.
        df = df.rename(
            columns={
                "Subregion": "Province",
                "Generation_Ratio": "FuelCategory_fraction",
            },
        )
        if "Electricity" in df.columns:
            df = df.drop(columns=["Electricity"])
        df = df.dropna(subset=["Code"])

        # Save cleaned results to parquet
        df = self._save_staged_parquet(df, parquet_name)
        self.logger.info(
            "Successfully processed and staged Energy Futures year "
            f"{self.config.energyfutures_year} to Parquet."
        )

        return df


##############################################################################
# MAIN
##############################################################################
if __name__ == '__main__':
    from electricitylci.config import Config
    from electricitylci.data import DataManager

    config = Config.from_yaml("tyler")
    data = DataManager(config)
    root_logger = data.config.get_logger()

    # Unit conversions (see also `convert_factor` utility method)
    from electricitylci.utils import UNIT_FACTORS
    UNIT_FACTORS

    # Generation year list (based on configuration settings).
    data.generation_years()

    # eLCI process metadata.
    data.load_process_metadata()

    # Census County FIPS.
    df = data.load_county_fips_reference()

    # EIA 7A. Public coal data.
    df = data.load_eia7a_public_coal(2021)
    df = data.load_eia7a_public_coal(2023)

    # EIA 860. Various sheets.
    ba_cols = [
        'plant_id', 'state', 'nerc_region',
        'balancing_authority_code', 'balancing_authority_name'
    ]
    df = data.load_eia860_sheet('plant', 2023, columns=ba_cols)
    df = data.load_eia860_sheet('enviro_assoc_nox', 2023)
    df = data.load_eia860_sheet('enviro_assoc_so2', 2023)
    df = data.load_eia860_sheet('generator_operable', 2023)
    df = data.load_eia860_sheet('enviro_equip_boiler_design', 2023)

    # EIA 923. Fuel receipts, generation and fuel, boiler fuel, and AEC
    df = data.load_eia923_fuel_receipts(2023, fuel_groups=['Coal'])
    df = data.load_eia923_generation_and_fuel(2023)
    df = data.load_eia923_boiler_fuel(2023)
    df = data.load_eia923_sched8_aec(2023)

    # EIA 930. Test bulk zip reader.
    data.config.use_eia_bulk_zip = True
    data.config.bypass_bulk_vintage = True
    df = data.load_eia930_dataset("net_gen")

    # EIA 930. Test EIA API.
    data.config.use_eia_bulk_zip = False
    df = data.load_eia930_dataset("net_gen")
    df = data.load_eia930_dataset("interchange")
    df = data.load_eia930_dataset("demand")

    # EIA 930. Balancing Authority Reference Table.
    df = data.preprocess_eia930_ref_data()

    # CER-REC. EnergyFutures Canadian BA generation data.
    df = data.preprocess_energyfutures_data()

    # Local datasets: EIA-to-NETL basin data frame map.
    data.eia_to_netl_basins
    data.coal_basins_to_state

    # Coal.
    # Upstream map
    df = data.build_upstream_coal_map(2023)
    # Mining LCI
    df = data.load_coal_mining_lci() # uses data.config.coal_model_year
    df = data.load_coal_mining_lci(2020)  # legacy coal model
    # Transport distances
    df = data.load_coal_transportation() # uses coal model and eia gen years
    df = data.load_coal_transportation(2020) # legacy transport data
    # Transport LCI
    df = data.load_coal_transport_2023_lci()