#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# fedefl.py
#
##############################################################################
# DOCUMENTATION
##############################################################################
__doc__ = """
This module defines the class, ``FedeflMapper``, which is used to perform
all the flow mapping from NETL and eLCI inventories to the Federal
Elementary Flow List (FEDEFL).

Comparison to the 2023 eLCI v3 implementation, the new method picks up the
previously unmapped '1,2,3-Trimethylbenzene' in upstream coal mining LCI.


Last updated: 2026-12-16
"""


###############################################################################
# REQUIRED MODULES
##############################################################################
import ast
from collections.abc import Callable
import logging
from pathlib import Path
from typing import Literal

import fedelemflowlist
import numpy as np
import pandas as pd


###############################################################################
# GLOBALS
##############################################################################
FedeflScope = Literal["full", "eLCI"]


##############################################################################
# CLASS DEFINITIONS
##############################################################################
class FedeflMapper:
    """Centralized Federal Elementary Flow List (FEDEFL) mapping and lookups."""

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Variables
    # ////////////////////////////////////////////////////////////////////////
    EMISSION_COMPARTMENTS = (
        "emission/air",
        "emission/ground",
        "emission/water",
    )
    '''tuple : Compartment paths for emissions.'''

    FEDEFL_IGNORE_DEDUP_COLS = ("Mapper", "Verifier", "LastUpdated")
    '''tuple : Columns to ignore when dropping duplicates from pandas DataFrame.'''

    FEDEFL_FULL_COLS = [
        "SourceListName",
        "SourceFlowName",
        "SourceFlowContext",
        "SourceUnit",
        "ConversionFactor",
        "TargetFlowName",
        "TargetFlowUUID",
        "TargetFlowContext",
        "TargetUnit",
    ]
    '''list : The list of column names for FEDEFL pandas DataFrame.'''


    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Initialization
    # ////////////////////////////////////////////////////////////////////////
    def __init__(self,
                 staged_dir: Path | str,
                 safe_convert: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
                 ) -> None:
        self.logger = logging.getLogger(__name__)
        self.staged_dir = Path(staged_dir)
        self.staged_dir.mkdir(parents=True, exist_ok=True)
        self._safe_convert = safe_convert or (lambda frame: frame)

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Static Methods
    # ////////////////////////////////////////////////////////////////////////
    @staticmethod
    def _is_missing(val: object) -> bool:
        """Return True for None, pd.NA, or float NaN scalars."""
        if val is None or val is pd.NA:
            return True
        if isinstance(val, float) and pd.isna(val):
            return True
        return False

    @staticmethod
    def assign_prime_context(df: pd.DataFrame) -> pd.DataFrame:
        """Assign ElementaryFlowPrimeContext ('emission', 'resource', 'technosphere')."""
        out = df.copy()
        compartment = out["Compartment"].astype("string").fillna("")
        flow_type = (
            out["FlowType"].astype("string").fillna("")
            if "FlowType" in out.columns
            else pd.Series("", index=out.index, dtype="string")
        )

        prime = pd.Series("", index=out.index, dtype="string")
        prime = prime.mask(
            compartment.str.contains("emission/", regex=False), "emission"
        )
        prime = prime.mask(
            compartment.str.contains("resource/", regex=False), "resource"
        )
        is_tech = flow_type.str.contains(
            "PRODUCT_FLOW", regex=False
        ) | flow_type.str.contains("WASTE_FLOW", regex=False)
        prime = prime.mask(is_tech, "technosphere")

        out["ElementaryFlowPrimeContext"] = prime.astype("string[pyarrow]")
        return out

    @staticmethod
    def parse_category_path(val: object) -> str:
        """Convert a serialized list, sequence, or string categoryPath into a slash-joined string."""
        if FedeflMapper._is_missing(val):
            return ""

        raw_parts: list[object]
        if isinstance(val, (list, tuple, np.ndarray)):
            raw_parts = list(val)
        else:
            text = str(val).strip()
            if not text or text.lower() in {"none", "nan", "<na>"}:
                return ""
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                raw_parts = [part.strip() for part in text.split(",")]
            else:
                if isinstance(parsed, (list, tuple)):
                    raw_parts = list(parsed)
                elif parsed is None:
                    return ""
                else:
                    raw_parts = [parsed]

        cleaned = [
            str(part).strip()
            for part in raw_parts
            if part is not None
            and not (isinstance(part, float) and np.isnan(part))
            and part is not pd.NA
            and str(part).strip() != ""
        ]
        joined = "/".join(cleaned)
        # NOTE: this is case sensitive and won't remove "Elementary flows/";
        # however, this method is used for the 2020 coal model, which uses the
        # title case.
        prefix = "Elementary Flows/"
        return joined.removeprefix(prefix)

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Private Methods
    # ////////////////////////////////////////////////////////////////////////
    def _build_flowlist_fallback_mapping(self) -> pd.DataFrame:
        """Convert fedelemflowlist.get_flows() into mapping rows with ConversionFactor=1.0.

        This mimics what's in `concat_map_upstream_databases` (combinator.py).
        """
        flows = fedelemflowlist.get_flows()
        cols = [
            c for c in ("Flowable", "Context", "Unit", "Flow UUID") if c in flows.columns]
        out = flows[cols].copy()
        out["SourceFlowName"] = out["Flowable"]
        out["SourceFlowContext"] = out["Context"]
        out["SourceUnit"] = out["Unit"]
        out["ConversionFactor"] = 1.0
        return out.rename(
            columns={
                "Flowable": "TargetFlowName",
                "Flow UUID": "TargetFlowUUID",
                "Context": "TargetFlowContext",
                "Unit": "TargetUnit",
            }
        )

    # \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\
    # Class Public Methods
    # ////////////////////////////////////////////////////////////////////////
    def correct_netl_flow_names(self,
                                df: pd.DataFrame,
                                amount_col: str = "FlowAmount",
                                force_reprocess: bool = False,
                                ) -> pd.DataFrame:
        """Replace NETL emission flows with FEDEFL ('eLCI') equivalents."""
        if df.empty:
            return df.copy()

        work = df.copy()
        orig_flow_name = work["FlowName"].copy()
        orig_compartment = work["Compartment"].copy()

        match_name = orig_flow_name.astype("string").str.lower().str.rstrip()
        match_comp = orig_compartment.astype("string").str.lower().str.rstrip()

        if "input" in work.columns:
            is_emission = work["input"].fillna(False).astype(bool) == False
            match_comp = match_comp.mask(
                is_emission & match_comp.str.contains("water", regex=False),
                "emission/water",
            )
            match_comp = match_comp.mask(
                is_emission & match_comp.str.contains("air", regex=False),
                "emission/air",
            )
            match_comp = match_comp.mask(
                is_emission & match_comp.str.contains("ground", regex=False),
                "emission/ground",
            )

        work["_match_name"] = match_name
        work["_match_comp"] = match_comp

        elci_map = self.get_mapping(
            scope="eLCI",
            append_full_for_elci=False,
            force_reprocess=force_reprocess,
        ).copy()

        dedup_subset = [
            c
            for c in elci_map.columns
            if c not in ("Mapper", "Verifier", "LastUpdated")
        ]
        if dedup_subset:
            elci_map = elci_map.drop_duplicates(
                subset=dedup_subset, keep="first")

        elci_map["_map_name"] = (
            elci_map["SourceFlowName"].astype("string").str.lower().str.rstrip()
        )
        elci_map["_map_comp"] = (
            elci_map["SourceFlowContext"]
            .astype("string")
            .str.lower()
            .str.rstrip()
        )
        elci_map = elci_map.drop_duplicates(
            subset=["_map_name", "_map_comp", "SourceUnit"], keep="first"
        )

        self.logger.info("Mapping emissions to FEDEFL")
        mapped_df = work.merge(
            elci_map,
            left_on=["_match_name", "_match_comp", "Unit"],
            right_on=["_map_name", "_map_comp", "SourceUnit"],
            how="left",
        )

        is_match = mapped_df["TargetFlowName"].notna()
        logging.info(f"Correcting {int(is_match.sum())} NETL flows")

        mapped_df["FlowName"] = orig_flow_name.to_numpy()
        mapped_df["Compartment"] = orig_compartment.to_numpy()

        mapped_df.loc[is_match, "FlowName"] = mapped_df.loc[
            is_match, "TargetFlowName"
        ]
        mapped_df.loc[is_match, "Compartment"] = mapped_df.loc[
            is_match, "TargetFlowContext"
        ]
        mapped_df.loc[is_match, "Unit"] = mapped_df.loc[
            is_match, "TargetUnit"
        ]

        # Correct for conversion factors
        if amount_col in mapped_df.columns and "ConversionFactor" in mapped_df.columns:
            cf = pd.to_numeric(
                mapped_df.loc[is_match, "ConversionFactor"], errors="coerce"
            ).fillna(1.0)
            amt = pd.to_numeric(
                mapped_df.loc[is_match, amount_col], errors="coerce"
            )
            mapped_df.loc[is_match, amount_col] = (amt * cf).astype("float64")

        if "FlowUUID" in mapped_df.columns:
            mapped_df.loc[is_match, "FlowUUID"] = mapped_df.loc[
                is_match, "TargetFlowUUID"
            ]
        elif "TargetFlowUUID" in mapped_df.columns:
            mapped_df["FlowUUID"] = mapped_df["TargetFlowUUID"]

        drop_cols = [
            "_match_name",
            "_match_comp",
            "_map_name",
            "_map_comp",
            *elci_map.columns,
        ]
        unique_drops = [c for c in dict.fromkeys(drop_cols) if c in mapped_df.columns]
        return self._safe_convert(
            mapped_df.drop(columns=unique_drops).reset_index(drop=True)
        )

    def get_mapping(self,
                    scope: FedeflScope = "full",
                    append_full_for_elci: bool = False,
                    force_reprocess: bool = False,
                    ) -> pd.DataFrame:
        """Load cached FEDEFL mapping table from Zstd Parquet or build from fedelemflowlist."""
        if scope not in ("full", "eLCI"):
            raise ValueError(
                f"Unsupported FEDEFL scope '{scope}'; expected 'full' or 'eLCI'."
            )

        suffix = (
            f"{scope}_with_full"
            if (scope == "eLCI" and append_full_for_elci)
            else scope
        )
        parquet_name = f"fedefl_mapping_{suffix}.parquet"
        cache_path = self.staged_dir / parquet_name

        if cache_path.is_file() and not force_reprocess:
            self.logger.info(f"Reading from cached {parquet_name}")
            return pd.read_parquet(
                cache_path, engine="pyarrow", dtype_backend="pyarrow"
            )

        if scope == "full":
            self.logger.info("Reading full FEDEFL flow map")
            raw_map = fedelemflowlist.get_flowmapping()
            keep_cols = [
                c for c in self.FEDEFL_FULL_COLS if c in raw_map.columns]
            mapped = raw_map[keep_cols].copy()
            mapped = mapped.drop_duplicates(
                subset=["SourceFlowName", "SourceFlowContext", "SourceUnit"],
                keep="first",
            )
        else:
            self.logger.info("Reading eLCI FEDEFL flow map")
            elci_map = fedelemflowlist.get_flowmapping("eLCI").copy()
            if append_full_for_elci:
                self.logger.info("Appending synthentic flow list to map")
                flowlist_rows = self._build_flowlist_fallback_mapping()
                mapped = pd.concat(
                    [elci_map, flowlist_rows], ignore_index=True, sort=False
                ).drop_duplicates(
                    subset=["SourceFlowName", "SourceFlowContext", "TargetFlowName"],
                    keep="first",
                )
            else:
                dedup_subset = [
                    c for c in elci_map.columns if c not in self.FEDEFL_IGNORE_DEDUP_COLS
                ]
                mapped = (
                    elci_map.drop_duplicates(subset=dedup_subset, keep="first")
                    if dedup_subset
                    else elci_map
                )

        mapped = self._safe_convert(mapped)

        # Prevent half-written / corrupt cache file by writing to tmp, then
        # swapping it to the full path.
        tmp_path = cache_path.with_suffix(".parquet.tmp")
        mapped.to_parquet(
            tmp_path, engine="pyarrow", compression="zstd", index=False
        )
        tmp_path.replace(cache_path)
        return mapped

    def map_flows(self,
                  df: pd.DataFrame,
                  scope: FedeflScope = "full",
                  amount_col: str = "FlowAmount",
                  simplify_emission_compartments: bool = False,
                  keep_source_list_name: bool = False,
                  append_full_for_elci: bool = False,
                  force_reprocess: bool = False,
                  ) -> pd.DataFrame:
        """Map inventory flows onto FEDEFL using 'full' or 'eLCI' mapping tables.

        Parameters
        ----------
        df : pandas.DataFrame
            Inventory flow table containing at least ``FlowName``,
            ``Compartment``, and ``Unit`` columns.
        scope : {"full", "eLCI"}, default "full"
            FEDEFL mapping table scope to use: "full" for the complete
            federal flow mapping or "eLCI" for the NETL unit process subset.
        amount_col : str, default "FlowAmount"
            Column name holding flow quantities to scale by ``ConversionFactor``
            when a mapping row matches.
        simplify_emission_compartments : bool, default False
            When True and ``input`` is False, collapse emission compartments
            containing ``"water"``, ``"air"``, or ``"ground"`` to
            ``"emission/water"``, ``"emission/air"``, or ``"emission/ground"``
            before joining.
        keep_source_list_name : bool, default False
            When True, retain ``SourceListName`` from the mapping table instead
            of dropping it with the other temporary mapping columns.
        append_full_for_elci : bool, default False
            When True with ``scope="eLCI"``, append synthetic mapping rows built
            from ``fedelemflowlist.get_flows()`` with ``ConversionFactor=1.0``
            before deduplicating on source/target flow names.
        force_reprocess : bool, default False
            When True, bypass and overwrite any existing Zstd Parquet cache file
            for the requested mapping configuration.

        """
        if df.empty:
            return df.copy()

        self.logger.info(f"Mapping flows to FEDEFL (scope='{scope}')")
        work = df.copy()
        orig_flow_name = work["FlowName"].copy()
        orig_compartment = work["Compartment"].copy()

        work["_match_name"] = (
            orig_flow_name.astype("string").str.lower().str.rstrip()
        )
        work["_match_comp"] = (
            orig_compartment.astype("string").str.lower().str.rstrip()
        )

        if simplify_emission_compartments and "input" in work.columns:
            is_emission = work["input"].fillna(False).astype(bool) == False
            work["_match_comp"] = work["_match_comp"].mask(
                is_emission
                & work["_match_comp"].str.contains("water", regex=False),
                "emission/water",
            )
            work["_match_comp"] = work["_match_comp"].mask(
                is_emission
                & work["_match_comp"].str.contains("air", regex=False),
                "emission/air",
            )
            work["_match_comp"] = work["_match_comp"].mask(
                is_emission
                & work["_match_comp"].str.contains("ground", regex=False),
                "emission/ground",
            )

        mapping = self.get_mapping(
            scope=scope,
            append_full_for_elci=append_full_for_elci,
            force_reprocess=force_reprocess,
        ).copy()
        mapping["_map_name"] = (
            mapping["SourceFlowName"].astype("string").str.lower().str.rstrip()
        )
        mapping["_map_comp"] = (
            mapping["SourceFlowContext"]
            .astype("string")
            .str.lower()
            .str.rstrip()
        )
        mapping = mapping.drop_duplicates(
            subset=["_map_name", "_map_comp", "SourceUnit"], keep="first"
        )

        merged = work.merge(
            mapping,
            left_on=["_match_name", "_match_comp", "Unit"],
            right_on=["_map_name", "_map_comp", "SourceUnit"],
            how="left",
        )

        is_match = merged["TargetFlowName"].notna()
        self.logger.info(
            f"Matched {int(is_match.sum())} flows to FEDEFL (scope='{scope}')"
        )

        merged["FlowName"] = orig_flow_name.to_numpy()
        merged["Compartment"] = orig_compartment.to_numpy()

        merged.loc[is_match, "FlowName"] = merged.loc[
            is_match, "TargetFlowName"
        ]
        merged.loc[is_match, "Compartment"] = merged.loc[
            is_match, "TargetFlowContext"
        ]
        merged.loc[is_match, "Unit"] = merged.loc[is_match, "TargetUnit"]

        if amount_col in merged.columns and "ConversionFactor" in merged.columns:
            cf = pd.to_numeric(
                merged.loc[is_match, "ConversionFactor"],
                errors="coerce").fillna(1.0)
            amt = pd.to_numeric(
                merged.loc[is_match, amount_col], errors="coerce"
            )
            merged.loc[is_match, amount_col] = (amt * cf).astype("float64")

        if "FlowUUID" in merged.columns:
            merged.loc[is_match, "FlowUUID"] = merged.loc[
                is_match, "TargetFlowUUID"
            ]
        elif "TargetFlowUUID" in merged.columns:
            merged["FlowUUID"] = merged["TargetFlowUUID"]

        if scope == "full":
            if "ElementaryFlowPrimeContext" not in merged.columns:
                merged["ElementaryFlowPrimeContext"] = pd.NA
            in_emission_comp = merged["Compartment"].isin(
                self.EMISSION_COMPARTMENTS)
            merged.loc[in_emission_comp, "ElementaryFlowPrimeContext"] = (
                "emission"
            )

        drop_cols = [
            "_match_name",
            "_match_comp",
            "_map_name",
            "_map_comp",
            "SourceFlowName",
            "SourceFlowContext",
            "SourceUnit",
            "TargetFlowName",
            "TargetFlowUUID",
            "TargetFlowContext",
            "TargetUnit",
            "ConversionFactor",
        ]
        if not keep_source_list_name:
            drop_cols.append("SourceListName")

        return merged.drop(
            columns=[c for c in drop_cols if c in merged.columns]
        ).reset_index(drop=True)
